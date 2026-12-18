"""Phase 2 API routes for secure device pairing, bridge events, and reply outcomes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.agent.orchestrator import AgentOrchestrator
from app.api.deps import (
    get_app_settings,
    get_db,
    get_orchestrator,
    get_stt_provider,
    get_temp_audio_store,
    get_tts_provider,
    require_api_token,
    require_device_auth,
)
from app.config import Settings
from app.voice.audio_storage import TempAudioStore
from app.voice.pipeline import VoicePipelineService
from app.voice.stt_base import SpeechToTextProvider
from app.voice.tts_base import TextToSpeechProvider
from app.db.bridge_repository import BridgeRepository
from app.db.models import DeviceModel, ProductivityPreferenceModel, ReplyInstructionModel
from app.db.repository import SessionRepository
from app.logging_config import get_logger
from app.schemas.agent import NormalizedInput
from app.schemas.bridge import (
    BridgeEventAck,
    CreatePairingCodeRequest,
    CreatePairingCodeResponse,
    DevicePairRequest,
    DevicePairResponse,
    DeviceStatusResponse,
    NormalizedBridgeEvent,
    PauseToggleRequest,
    PendingReplyInstructionOut,
    ReplyOutcomeRequest,
    VoiceIngestAck,
)

logger = get_logger(__name__)

bridge_router = APIRouter()


@bridge_router.post(
    "/api/v1/devices/pairing-codes",
    response_model=CreatePairingCodeResponse,
    dependencies=[Depends(require_api_token)],
    tags=["devices"],
)
def create_pairing_code(
    payload: CreatePairingCodeRequest,
    db: Session = Depends(get_db),
) -> CreatePairingCodeResponse:
    """Admin-only endpoint to issue a short-lived, single-use pairing code."""
    repo = BridgeRepository(db)
    raw_code, record = repo.create_pairing_code(
        device_name=payload.device_name,
        ttl_minutes=payload.ttl_minutes,
    )
    SessionRepository(db).record_audit(
        event_type="pairing_code_created",
        status="success",
        actor="admin",
        detail_json={"device_name": payload.device_name, "pairing_id": record.id},
    )
    return CreatePairingCodeResponse(
        pairing_code=raw_code,
        device_name=record.device_name,
        expires_at=record.expires_at,
    )


@bridge_router.post(
    "/api/v1/devices/{device_id}/revoke",
    response_model=DeviceStatusResponse,
    dependencies=[Depends(require_api_token)],
    tags=["devices"],
)
def revoke_device(device_id: str, db: Session = Depends(get_db)) -> DeviceStatusResponse:
    """Admin-only endpoint to revoke an enrolled Android device's credentials."""
    repo = BridgeRepository(db)
    device = repo.revoke_device(device_id)
    if device is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found.")
    SessionRepository(db).record_audit(
        event_type="device_revoked",
        status="success",
        actor="admin",
        detail_json={"device_id": device.id},
    )
    return DeviceStatusResponse(
        device_id=device.id,
        device_name=device.device_name,
        is_active=device.is_active,
        is_paused=device.is_paused,
        last_seen_at=device.last_seen_at,
    )


@bridge_router.post("/api/v1/bridge/pair", response_model=DevicePairResponse, tags=["bridge"])
def pair_device(payload: DevicePairRequest, db: Session = Depends(get_db)) -> DevicePairResponse:
    """Exchange a single-use pairing code for device-specific credentials."""
    repo = BridgeRepository(db)
    result = repo.consume_pairing_code(
        raw_code=payload.pairing_code,
        device_name=payload.device_name,
        platform=payload.platform,
        os_version=payload.os_version,
        app_version=payload.app_version,
    )
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, expired, or already used pairing code.",
        )
    device, raw_token = result
    SessionRepository(db).record_audit(
        event_type="device_paired",
        status="success",
        actor="bridge",
        detail_json={"device_id": device.id, "os_version": device.os_version},
    )
    return DevicePairResponse(
        device_id=device.id,
        device_token=raw_token,
        device_name=device.device_name,
    )


@bridge_router.get("/api/v1/bridge/status", response_model=DeviceStatusResponse, tags=["bridge"])
def get_bridge_status(device: DeviceModel = Depends(require_device_auth)) -> DeviceStatusResponse:
    """Verify device authentication and return current bridge status."""
    return DeviceStatusResponse(
        device_id=device.id,
        device_name=device.device_name,
        is_active=device.is_active,
        is_paused=device.is_paused,
        last_seen_at=device.last_seen_at,
    )


@bridge_router.post("/api/v1/bridge/pause", response_model=DeviceStatusResponse, tags=["bridge"])
def set_bridge_pause(
    payload: PauseToggleRequest,
    device: DeviceModel = Depends(require_device_auth),
    db: Session = Depends(get_db),
) -> DeviceStatusResponse:
    """Pause or resume event forwarding for this device."""
    updated = BridgeRepository(db).set_device_paused(device, payload.paused)
    return DeviceStatusResponse(
        device_id=updated.id,
        device_name=updated.device_name,
        is_active=updated.is_active,
        is_paused=updated.is_paused,
        last_seen_at=updated.last_seen_at,
    )


@bridge_router.post("/api/v1/bridge/token/rotate", tags=["bridge"])
def rotate_bridge_token(
    device: DeviceModel = Depends(require_device_auth),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Rotate the authenticated device's bearer token."""
    new_token = BridgeRepository(db).rotate_device_token(device)
    SessionRepository(db).record_audit(
        event_type="device_token_rotated",
        status="success",
        actor="bridge",
        detail_json={"device_id": device.id},
    )
    return {"device_id": device.id, "device_token": new_token}


@bridge_router.post("/api/v1/bridge/events", response_model=BridgeEventAck, tags=["bridge"])
def ingest_bridge_event(
    event: NormalizedBridgeEvent,
    device: DeviceModel = Depends(require_device_auth),
    db: Session = Depends(get_db),
    orchestrator: AgentOrchestrator = Depends(get_orchestrator),
    settings: Settings = Depends(get_app_settings),
) -> BridgeEventAck:
    """Ingest a normalized event from the Android bridge and forward eligible text to Phase 1 orchestrator."""
    if event.device_id != device.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Event device_id does not match authenticated device.",
        )

    bridge_repo = BridgeRepository(db)
    idem_key = f"{device.id}:{event.event_id}"
    existing = bridge_repo.get_processed_event(idem_key)
    if existing is not None:
        pending_id: str | None = None
        pending_text: str | None = None
        pending_conv: str | None = None
        if existing.session_id:
            from datetime import datetime, timedelta, timezone
            from sqlalchemy import desc, select

            cutoff = datetime.now(timezone.utc) - timedelta(minutes=15)
            pending_row = db.scalars(
                select(ReplyInstructionModel)
                .where(
                    ReplyInstructionModel.device_id == device.id,
                    ReplyInstructionModel.session_id == existing.session_id,
                    ReplyInstructionModel.status == "pending",
                    ReplyInstructionModel.created_at >= cutoff,
                )
                .order_by(desc(ReplyInstructionModel.created_at))
                .limit(1)
            ).first()
            if pending_row is not None:
                pending_id = pending_row.id
                pending_text = pending_row.reply_text
                pending_conv = pending_row.conversation_identifier
        return BridgeEventAck(
            event_id=event.event_id,
            status="duplicate",
            session_id=existing.session_id,
            pending_reply_id=pending_id,
            pending_reply_text=pending_text,
            conversation_identifier=pending_conv,
        )

    if device.is_paused:
        bridge_repo.record_processed_event(
            idempotency_key=idem_key,
            device_id=device.id,
            event_type=event.event_type,
            status="ignored_paused",
        )
        return BridgeEventAck(event_id=event.event_id, status="ignored_paused")

    text = (event.message_text or "").strip()
    _system_texts = {
        "checking for new messages",
        "checking for new calls",
        "ongoing voice call",
        "ongoing video call",
        "incoming voice call",
        "incoming video call",
        "missed voice call",
        "missed video call",
        "this message was deleted",
        "you deleted this message",
        "waiting for this message",
    }
    if event.is_redacted or not text or text.lower() in _system_texts:
        bridge_repo.record_processed_event(
            idempotency_key=idem_key,
            device_id=device.id,
            event_type=event.event_type,
            status="ignored_non_text",
        )
        return BridgeEventAck(event_id=event.event_id, status="ignored_non_text")

    channel = "whatsapp_android"
    conv_id = event.conversation_identifier or event.sender_display_name
    existing_session = (
        bridge_repo.find_latest_session_for_conversation(channel, conv_id) if conv_id else None
    )

    normalized = NormalizedInput(
        session_id=existing_session.id if existing_session else None,
        channel=channel,
        external_user_id=conv_id,
        message=text,
        metadata={
            "source_application": event.source_application,
            "sender_display_name": event.sender_display_name,
            "is_group": event.is_group,
            "event_type": event.event_type,
            "reply_actions_available": len(event.available_reply_actions) > 0,
        },
    )
    agent_resp = orchestrator.handle_turn(normalized)

    bridge_repo.record_processed_event(
        idempotency_key=idem_key,
        device_id=device.id,
        event_type=event.event_type,
        status="processed",
        session_id=agent_resp.session_id,
    )

    pending_reply_id: str | None = None
    pending_reply_text: str | None = None
    pref = db.get(ProductivityPreferenceModel, "owner")
    agent_paused = pref.agent_paused if pref else False

    if (
        settings.enable_bridge_auto_reply
        and not agent_paused
        and conv_id
        and event.available_reply_actions
        and agent_resp.reply
    ):
        from datetime import datetime, timedelta, timezone
        from sqlalchemy import desc, select
        from app.db.models import ContactModel
        from app.intelligence.contact_resolver import ContactResolver
        from app.security.policy import evaluate_input_policy

        # Check selective auto-reply policy:
        # - Group chats: NEVER spam unknown group participants; allow only if the group itself is enabled.
        # - 1-on-1 DMs: Unknown/unsaved sender ("unresolved") is ALWAYS eligible;
        #   saved contact ("resolved") is eligible ONLY if contact.auto_reply_enabled is True.
        sender_allowed = False
        if event.is_group:
            res_group = ContactResolver(db).resolve(conv_id, user_id="owner")
            if res_group.status == "resolved" and res_group.resolved_contact is not None:
                group_row = db.get(ContactModel, res_group.resolved_contact.id)
                sender_allowed = bool(group_row and group_row.auto_reply_enabled)
        else:
            sender_lookup = event.sender_display_name or conv_id
            res_contact = ContactResolver(db).resolve(sender_lookup, user_id="owner")
            if res_contact.status == "unresolved":
                sender_allowed = True
            elif res_contact.status == "resolved" and res_contact.resolved_contact is not None:
                contact_row = db.get(ContactModel, res_contact.resolved_contact.id)
                sender_allowed = bool(contact_row and contact_row.auto_reply_enabled)

        # Never auto-reply to sensitive OTP/financial/credential triggers
        sensitive_check = evaluate_input_policy(text, is_untrusted_external=False)
        if sender_allowed and sensitive_check.allowed:
            recent_cutoff = datetime.now(timezone.utc) - timedelta(seconds=5)
            recent_reply = db.scalars(
                select(ReplyInstructionModel)
                .where(
                    ReplyInstructionModel.device_id == device.id,
                    ReplyInstructionModel.conversation_identifier == conv_id,
                    ReplyInstructionModel.created_at >= recent_cutoff,
                )
                .order_by(desc(ReplyInstructionModel.created_at))
                .limit(1)
            ).first()

            echo_cutoff = datetime.now(timezone.utc) - timedelta(seconds=60)
            last_reply = db.scalars(
                select(ReplyInstructionModel)
                .where(
                    ReplyInstructionModel.device_id == device.id,
                    ReplyInstructionModel.conversation_identifier == conv_id,
                    ReplyInstructionModel.created_at >= echo_cutoff,
                )
                .order_by(desc(ReplyInstructionModel.created_at))
                .limit(1)
            ).first()
            is_echo = last_reply is not None and last_reply.reply_text.strip() == text
            if recent_reply is None and not is_echo:
                reply_row = ReplyInstructionModel(
                    device_id=device.id,
                    session_id=agent_resp.session_id,
                    conversation_identifier=conv_id,
                    reply_text=agent_resp.reply[:2000],
                    status="pending",
                )
                db.add(reply_row)
                db.commit()
                db.refresh(reply_row)
                pending_reply_id = reply_row.id
                pending_reply_text = reply_row.reply_text

    logger.info(
        "Bridge event processed",
        extra={"extra_fields": {"device_id": device.id, "session_id": agent_resp.session_id}},
    )
    return BridgeEventAck(
        event_id=event.event_id,
        status="processed",
        session_id=agent_resp.session_id,
        agent_reply_preview=agent_resp.reply[:200],
        pending_reply_id=pending_reply_id,
        pending_reply_text=pending_reply_text,
        conversation_identifier=conv_id,
    )


@bridge_router.get(
    "/api/v1/bridge/replies/pending",
    response_model=list[PendingReplyInstructionOut],
    tags=["bridge"],
)
def get_pending_replies(
    device: DeviceModel = Depends(require_device_auth),
    db: Session = Depends(get_db),
) -> list[PendingReplyInstructionOut]:
    """Return pending authorized reply instructions for this Android device."""
    rows = BridgeRepository(db).list_pending_replies(device_id=device.id)
    return [
        PendingReplyInstructionOut(
            reply_id=r.id,
            conversation_identifier=r.conversation_identifier,
            reply_text=r.reply_text,
            created_at=r.created_at,
        )
        for r in rows
    ]


@bridge_router.post("/api/v1/bridge/replies/{reply_id}/outcome", tags=["bridge"])
def report_reply_outcome(
    reply_id: str,
    payload: ReplyOutcomeRequest,
    device: DeviceModel = Depends(require_device_auth),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Record honest Android RemoteInput execution outcome (accepted / failed / expired)."""
    updated = BridgeRepository(db).update_reply_outcome(
        reply_id=reply_id,
        device_id=device.id,
        status=payload.status,
        failure_reason=payload.failure_reason,
    )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reply instruction not found.")
    SessionRepository(db).record_audit(
        event_type="bridge_reply_outcome",
        status=payload.status,
        session_id=updated.session_id,
        actor="bridge",
        detail_json={
            "reply_id": reply_id,
            "device_id": device.id,
            "failure_reason": payload.failure_reason,
        },
    )
    return {"reply_id": reply_id, "status": updated.status}


@bridge_router.post("/api/v1/bridge/voice", response_model=VoiceIngestAck, tags=["bridge"])
async def ingest_voice_note(
    file: UploadFile = File(...),
    idempotency_key: str | None = Form(default=None),
    conversation_identifier: str | None = Form(default=None),
    sender_display_name: str | None = Form(default=None),
    is_external_sender: bool = Form(default=True),
    generate_tts: bool = Form(default=False),
    language_hint: str | None = Form(default=None),
    device: DeviceModel = Depends(require_device_auth),
    db: Session = Depends(get_db),
    orchestrator: AgentOrchestrator = Depends(get_orchestrator),
    stt_provider: SpeechToTextProvider = Depends(get_stt_provider),
    tts_provider: TextToSpeechProvider | None = Depends(get_tts_provider),
    temp_store: TempAudioStore = Depends(get_temp_audio_store),
    settings: Settings = Depends(get_app_settings),
) -> VoiceIngestAck:
    """Ingest a user-shared WhatsApp voice note, transcribe via STT, and run Phase 3 intelligence."""
    raw_bytes = await file.read(settings.max_voice_file_bytes + 1)
    pipeline = VoicePipelineService(
        db=db,
        orchestrator=orchestrator,
        stt_provider=stt_provider,
        temp_store=temp_store,
        tts_provider=tts_provider,
        max_file_bytes=settings.max_voice_file_bytes,
        max_duration_seconds=settings.max_voice_duration_seconds,
    )
    res = pipeline.process_voice_note(
        device_id=device.id,
        user_id="owner",
        filename=file.filename or "voice_note.ogg",
        content_type=file.content_type,
        raw_bytes=raw_bytes,
        idempotency_key=idempotency_key,
        conversation_identifier=conversation_identifier,
        sender_display_name=sender_display_name,
        is_external_sender=is_external_sender,
        generate_tts=generate_tts,
        language_hint=language_hint,
    )
    return VoiceIngestAck(
        ingest_id=res.job_id,
        device_id=device.id,
        filename=file.filename or "voice_note.ogg",
        content_type=(file.content_type or "audio/ogg").split(";")[0].strip().lower(),
        size_bytes=len(raw_bytes),
        status=res.status,
        transcript=res.transcript,
        detected_language=res.detected_language,
        transcript_confidence=res.transcript_confidence,
        is_uncertain=res.is_uncertain,
        session_id=res.session_id,
        agent_reply=res.agent_reply,
        proactive_suggestion=res.proactive_suggestion,
        tts_generated=res.tts_generated,
        tts_content_type=res.tts_content_type,
        audio_delivery_supported=res.audio_delivery_supported,
    )
