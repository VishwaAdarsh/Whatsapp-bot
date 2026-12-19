"""Phase 2+ API routes for secure device pairing, traced bridge events, reply lifecycle, and voice."""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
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
from app.db.bridge_repository import BridgeRepository, ReplyStateTransitionError
from app.db.models import (
    ContactModel,
    DeviceModel,
    MessageModel,
    ProductivityPreferenceModel,
    ReplyInstructionModel,
)
from app.db.repository import SessionRepository
from app.db.session import check_database_connection
from app.intelligence.contact_resolver import ContactResolver
from app.llm.base import LLMProviderError
from app.logging_config import get_logger
from app.observability import mask_identifier, metrics, new_trace_id
from app.schemas.agent import AgentResponse, NormalizedInput
from app.schemas.bridge import (
    BridgeEventAck,
    BridgeEventStage,
    CreatePairingCodeRequest,
    CreatePairingCodeResponse,
    DevicePairRequest,
    DevicePairResponse,
    DeviceStatusResponse,
    NormalizedBridgeEvent,
    PauseToggleRequest,
    PendingReplyInstructionOut,
    ReplyDecisionOut,
    ReplyDecisionStatus,
    ReplyInstructionLifecycle,
    ReplyOutcomeRequest,
    ReplyReasonCode,
    VoiceIngestAck,
)
from app.security.policy import evaluate_input_policy
from app.voice.audio_storage import TempAudioStore
from app.voice.pipeline import VoicePipelineService
from app.voice.stt_base import SpeechToTextProvider
from app.voice.tts_base import TextToSpeechProvider

logger = get_logger(__name__)

bridge_router = APIRouter()

_IGNORED_SYSTEM_TEXTS = frozenset(
    {
        "checking for new messages",
        "checking for new calls",
        "calling…",
        "calling...",
        "ringing…",
        "ringing...",
        "connecting…",
        "connecting...",
        "whatsapp voice call",
        "whatsapp video call",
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
)


class BridgeProcessingError(RuntimeError):
    """Structured retryable/permanent error raised during bridge event processing."""

    def __init__(
        self,
        *,
        status_code: int,
        trace_id: str,
        reason_code: ReplyReasonCode,
        processing_stage: str,
        detail: str,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.trace_id = trace_id
        self.reason_code = reason_code
        self.processing_stage = processing_stage
        self.detail = detail


_EVENT_LOCKS_GUARD = threading.Lock()
_EVENT_LOCKS: dict[str, tuple[threading.Lock, int]] = {}


@contextmanager
def _acquire_event_lock(idem_key: str) -> Iterator[None]:
    """Serialize concurrent requests sharing the same device:event_id without blocking distinct events."""
    with _EVENT_LOCKS_GUARD:
        entry = _EVENT_LOCKS.get(idem_key)
        if entry is None:
            lock = threading.Lock()
            _EVENT_LOCKS[idem_key] = (lock, 1)
        else:
            lock, waiters = entry
            _EVENT_LOCKS[idem_key] = (lock, waiters + 1)
    lock.acquire()
    try:
        yield
    finally:
        lock.release()
        with _EVENT_LOCKS_GUARD:
            cur = _EVENT_LOCKS.get(idem_key)
            if cur is not None:
                lk, waiters = cur
                if waiters <= 1:
                    _EVENT_LOCKS.pop(idem_key, None)
                else:
                    _EVENT_LOCKS[idem_key] = (lk, waiters - 1)


def _has_usable_reply_action(actions: list[Any]) -> bool:
    """Verify at least one notification action has both a PendingIntent and free-form RemoteInput."""
    return any(bool(a.supports_free_form and getattr(a, "has_pending_intent", True)) for a in actions)


def _evaluate_reply_policy(
    *,
    db: Session,
    device: DeviceModel,
    event: NormalizedBridgeEvent,
    conv_id: str | None,
    text: str,
    agent_resp: AgentResponse,
    settings: Settings,
    agent_paused: bool,
) -> ReplyDecisionOut:
    """Evaluate all ordered auto-reply eligibility gates and return an explicit decision."""
    if not settings.enable_bridge_auto_reply:
        return ReplyDecisionOut(
            status=ReplyDecisionStatus.SKIPPED,
            reason_code=ReplyReasonCode.AUTO_REPLY_DISABLED,
            detail="Global ENABLE_BRIDGE_AUTO_REPLY is disabled.",
        )
    if agent_paused:
        return ReplyDecisionOut(
            status=ReplyDecisionStatus.SKIPPED,
            reason_code=ReplyReasonCode.AGENT_PAUSED,
            detail="Agent is currently paused by owner.",
        )
    if not conv_id:
        return ReplyDecisionOut(
            status=ReplyDecisionStatus.SKIPPED,
            reason_code=ReplyReasonCode.MISSING_CONVERSATION_ID,
            detail="Missing conversation_identifier and sender_display_name.",
        )
    if not _has_usable_reply_action(event.available_reply_actions):
        return ReplyDecisionOut(
            status=ReplyDecisionStatus.SKIPPED,
            reason_code=ReplyReasonCode.NO_REPLY_ACTION,
            detail="Notification lacks a compatible free-form RemoteInput action with PendingIntent.",
        )
    if agent_resp.ai_empty_reply or not (agent_resp.reply or "").strip():
        return ReplyDecisionOut(
            status=ReplyDecisionStatus.SKIPPED,
            reason_code=ReplyReasonCode.EMPTY_AI_REPLY,
            detail="AI provider returned an empty reply.",
        )

    resolver = ContactResolver(db)
    if event.is_group:
        res_group = resolver.resolve(conv_id, user_id="owner")
        group_allowed = False
        if res_group.status == "resolved" and res_group.resolved_contact is not None:
            group_row = db.get(ContactModel, res_group.resolved_contact.id)
            group_allowed = bool(group_row and group_row.auto_reply_enabled)
        if not group_allowed:
            return ReplyDecisionOut(
                status=ReplyDecisionStatus.SKIPPED,
                reason_code=ReplyReasonCode.GROUP_AUTO_REPLY_DISABLED,
                detail="Group conversation does not have auto-reply enabled.",
            )
    else:
        sender_lookup = event.sender_display_name or conv_id
        res_contact = resolver.resolve(sender_lookup, user_id="owner")
        if res_contact.status == "resolved" and res_contact.resolved_contact is not None:
            contact_row = db.get(ContactModel, res_contact.resolved_contact.id)
            if not (contact_row and contact_row.auto_reply_enabled):
                return ReplyDecisionOut(
                    status=ReplyDecisionStatus.SKIPPED,
                    reason_code=ReplyReasonCode.CONTACT_AUTO_REPLY_DISABLED,
                    detail="Saved contact has auto_reply_enabled=False.",
                )
        elif res_contact.status == "ambiguous":
            return ReplyDecisionOut(
                status=ReplyDecisionStatus.SKIPPED,
                reason_code=ReplyReasonCode.CONTACT_AUTO_REPLY_DISABLED,
                detail="Ambiguous contact match; auto-reply withheld for safety.",
            )

    sensitive_check = evaluate_input_policy(text, is_untrusted_external=False)
    if not sensitive_check.allowed:
        return ReplyDecisionOut(
            status=ReplyDecisionStatus.SKIPPED,
            reason_code=ReplyReasonCode.SENSITIVE_POLICY_BLOCKED,
            detail=sensitive_check.reason,
        )

    now = datetime.now(timezone.utc)
    echo_cutoff = now - timedelta(seconds=60)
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
    if last_reply is not None and last_reply.reply_text.strip() == text:
        return ReplyDecisionOut(
            status=ReplyDecisionStatus.SKIPPED,
            reason_code=ReplyReasonCode.REPLY_ECHO_SUPPRESSED,
            detail="Incoming notification matched recently sent reply echo within 60s.",
        )

    return ReplyDecisionOut(
        status=ReplyDecisionStatus.QUEUED,
        reason_code=ReplyReasonCode.REPLY_QUEUED,
        detail="Eligible for Android RemoteInput dispatch.",
    )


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
def get_bridge_status(
    request: Request,
    device: DeviceModel = Depends(require_device_auth),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> DeviceStatusResponse:
    """Verify device authentication and return current bridge & backend readiness status."""
    db_ok = check_database_connection(request.app.state.engine)
    pref = db.get(ProductivityPreferenceModel, "owner")
    return DeviceStatusResponse(
        device_id=device.id,
        device_name=device.device_name,
        is_active=device.is_active,
        is_paused=device.is_paused,
        last_seen_at=device.last_seen_at,
        database_connected=db_ok,
        agent_paused=pref.agent_paused if pref else False,
        enable_bridge_auto_reply=settings.enable_bridge_auto_reply,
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
    """Ingest a normalized event with trace ID, explicit policy decisions, and atomic persistence."""
    started_at = time.perf_counter()
    trace_id = event.trace_id or new_trace_id()
    conv_id = event.conversation_identifier or event.sender_display_name
    conv_ref = mask_identifier(conv_id)
    metrics.inc("bridge_events_received_total", status="received")

    if event.device_id != device.id:
        metrics.inc("bridge_events_failed_total", reason_code="DEVICE_MISMATCH")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Event device_id does not match authenticated device.",
        )

    bridge_repo = BridgeRepository(db)
    idem_key = f"{device.id}:{event.event_id}"

    def _duplicate_ack_from_existing(existing_row) -> BridgeEventAck:
        effective_trace = existing_row.trace_id or trace_id
        try:
            pending_row = bridge_repo.find_recoverable_reply_for_event(
                device_id=device.id,
                event_id=event.event_id,
                session_id=existing_row.session_id,
            )
        except SQLAlchemyError as exc:
            db.rollback()
            metrics.inc("database_operation_errors_total", operation="read")
            metrics.inc("bridge_events_failed_total", reason_code=ReplyReasonCode.DATABASE_READ_FAILED.value)
            raise BridgeProcessingError(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                trace_id=effective_trace,
                reason_code=ReplyReasonCode.DATABASE_READ_FAILED,
                processing_stage=BridgeEventStage.RETRYABLE_FAILURE.value,
                detail="Database read failed while recovering pending reply.",
            ) from exc

        metrics.inc("bridge_events_processed_total", status="duplicate", reason_code=ReplyReasonCode.EVENT_DUPLICATE.value)
        if pending_row is not None:
            return BridgeEventAck(
                event_id=event.event_id,
                status="duplicate",
                trace_id=effective_trace,
                processing_stage=BridgeEventStage.REPLY_QUEUED.value,
                reply_decision=ReplyDecisionOut(
                    status=ReplyDecisionStatus.QUEUED,
                    reason_code=ReplyReasonCode.EVENT_DUPLICATE,
                    detail="Duplicate event recovered unexecuted pending reply.",
                ),
                session_id=existing_row.session_id,
                pending_reply_id=pending_row.id,
                pending_reply_text=pending_row.reply_text,
                conversation_identifier=pending_row.conversation_identifier,
            )
        return BridgeEventAck(
            event_id=event.event_id,
            status="duplicate",
            trace_id=effective_trace,
            processing_stage=existing_row.processing_stage or BridgeEventStage.DEDUPLICATED.value,
            reply_decision=ReplyDecisionOut(
                status=ReplyDecisionStatus.SKIPPED,
                reason_code=ReplyReasonCode.EVENT_DUPLICATE,
                detail=f"Event already processed (prior reason: {existing_row.decision_reason_code or existing_row.status}).",
            ),
            session_id=existing_row.session_id,
        )

    with _acquire_event_lock(idem_key):
        return _ingest_bridge_event_locked(
            event=event,
            device=device,
            db=db,
            orchestrator=orchestrator,
            settings=settings,
            bridge_repo=bridge_repo,
            idem_key=idem_key,
            started_at=started_at,
            trace_id=trace_id,
            conv_id=conv_id,
            conv_ref=conv_ref,
            duplicate_builder=_duplicate_ack_from_existing,
        )


def _ingest_bridge_event_locked(
    *,
    event: NormalizedBridgeEvent,
    device: DeviceModel,
    db: Session,
    orchestrator: AgentOrchestrator,
    settings: Settings,
    bridge_repo: BridgeRepository,
    idem_key: str,
    started_at: float,
    trace_id: str,
    conv_id: str | None,
    conv_ref: str | None,
    duplicate_builder,
) -> BridgeEventAck:
    try:
        existing = bridge_repo.get_processed_event(idem_key)
    except SQLAlchemyError as exc:
        db.rollback()
        metrics.inc("database_operation_errors_total", operation="read")
        metrics.inc("bridge_events_failed_total", reason_code=ReplyReasonCode.DATABASE_READ_FAILED.value)
        logger.error(
            "Database read failed checking bridge event idempotency",
            extra={"extra_fields": {"trace_id": trace_id, "device_id": device.id[:8], "stage": BridgeEventStage.DEDUPLICATED.value}},
        )
        raise BridgeProcessingError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            trace_id=trace_id,
            reason_code=ReplyReasonCode.DATABASE_READ_FAILED,
            processing_stage=BridgeEventStage.RETRYABLE_FAILURE.value,
            detail="Database read failed while checking event deduplication.",
        ) from exc

    if existing is not None:
        return duplicate_builder(existing)

    if device.is_paused:
        decision = ReplyDecisionOut(
            status=ReplyDecisionStatus.SKIPPED,
            reason_code=ReplyReasonCode.AGENT_PAUSED,
            detail="Device bridge forwarding is paused.",
        )
        try:
            bridge_repo.record_processed_event(
                idempotency_key=idem_key,
                device_id=device.id,
                event_type=event.event_type,
                status="ignored_paused",
                trace_id=trace_id,
                processing_stage=BridgeEventStage.SKIPPED.value,
                decision_status=decision.status.value,
                decision_reason_code=decision.reason_code.value,
                event_timestamp_utc=event.event_timestamp,
            )
        except SQLAlchemyError as exc:
            db.rollback()
            metrics.inc("database_operation_errors_total", operation="write")
            raise BridgeProcessingError(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                trace_id=trace_id,
                reason_code=ReplyReasonCode.DATABASE_WRITE_FAILED,
                processing_stage=BridgeEventStage.RETRYABLE_FAILURE.value,
                detail="Database write failed while recording paused event.",
            ) from exc
        metrics.inc("bridge_events_processed_total", status="ignored_paused", reason_code=decision.reason_code.value)
        metrics.inc("auto_reply_skipped_total", reason_code=decision.reason_code.value)
        return BridgeEventAck(
            event_id=event.event_id,
            status="ignored_paused",
            trace_id=trace_id,
            processing_stage=BridgeEventStage.SKIPPED.value,
            reply_decision=decision,
        )

    text = (event.message_text or "").strip()
    if event.is_redacted or not text or text.lower() in _IGNORED_SYSTEM_TEXTS:
        decision = ReplyDecisionOut(
            status=ReplyDecisionStatus.SKIPPED,
            reason_code=ReplyReasonCode.NON_TEXT_EVENT,
            detail="Redacted, empty, or WhatsApp system notification ignored.",
        )
        try:
            bridge_repo.record_processed_event(
                idempotency_key=idem_key,
                device_id=device.id,
                event_type=event.event_type,
                status="ignored_non_text",
                trace_id=trace_id,
                processing_stage=BridgeEventStage.SKIPPED.value,
                decision_status=decision.status.value,
                decision_reason_code=decision.reason_code.value,
                event_timestamp_utc=event.event_timestamp,
            )
        except SQLAlchemyError as exc:
            db.rollback()
            metrics.inc("database_operation_errors_total", operation="write")
            raise BridgeProcessingError(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                trace_id=trace_id,
                reason_code=ReplyReasonCode.DATABASE_WRITE_FAILED,
                processing_stage=BridgeEventStage.RETRYABLE_FAILURE.value,
                detail="Database write failed while recording ignored non-text event.",
            ) from exc
        metrics.inc("bridge_events_processed_total", status="ignored_non_text", reason_code=decision.reason_code.value)
        metrics.inc("auto_reply_skipped_total", reason_code=decision.reason_code.value)
        return BridgeEventAck(
            event_id=event.event_id,
            status="ignored_non_text",
            trace_id=trace_id,
            processing_stage=BridgeEventStage.SKIPPED.value,
            reply_decision=decision,
        )

    channel = "whatsapp_android"
    try:
        existing_session = (
            bridge_repo.find_latest_session_for_conversation(channel, conv_id) if conv_id else None
        )
        pref = db.get(ProductivityPreferenceModel, "owner")
        agent_paused = pref.agent_paused if pref else False
    except SQLAlchemyError as exc:
        db.rollback()
        metrics.inc("database_operation_errors_total", operation="read")
        metrics.inc("bridge_events_failed_total", reason_code=ReplyReasonCode.DATABASE_READ_FAILED.value)
        raise BridgeProcessingError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            trace_id=trace_id,
            reason_code=ReplyReasonCode.DATABASE_READ_FAILED,
            processing_stage=BridgeEventStage.RETRYABLE_FAILURE.value,
            detail="Database read failed while resolving conversation or agent state.",
        ) from exc

    if agent_paused:
        decision = ReplyDecisionOut(
            status=ReplyDecisionStatus.SKIPPED,
            reason_code=ReplyReasonCode.AGENT_PAUSED,
            detail="Global emergency kill switch (agent_paused) is active.",
        )
        try:
            bridge_repo.record_processed_event(
                idempotency_key=idem_key,
                device_id=device.id,
                event_type=event.event_type,
                status="ignored_paused",
                session_id=existing_session.id if existing_session else None,
                trace_id=trace_id,
                processing_stage=BridgeEventStage.SKIPPED.value,
                decision_status=decision.status.value,
                decision_reason_code=decision.reason_code.value,
                event_timestamp_utc=event.event_timestamp,
            )
        except SQLAlchemyError as exc:
            db.rollback()
            metrics.inc("database_operation_errors_total", operation="write")
            raise BridgeProcessingError(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                trace_id=trace_id,
                reason_code=ReplyReasonCode.DATABASE_WRITE_FAILED,
                processing_stage=BridgeEventStage.RETRYABLE_FAILURE.value,
                detail="Database write failed while recording paused agent state.",
            ) from exc
        metrics.inc("bridge_events_processed_total", status="ignored_paused", reason_code=decision.reason_code.value)
        metrics.inc("auto_reply_skipped_total", reason_code=decision.reason_code.value)
        return BridgeEventAck(
            event_id=event.event_id,
            status="ignored_paused",
            trace_id=trace_id,
            processing_stage=BridgeEventStage.SKIPPED.value,
            reply_decision=decision,
            session_id=existing_session.id if existing_session else None,
        )

    normalized = NormalizedInput(
        session_id=existing_session.id if existing_session else None,
        channel=channel,
        external_user_id=conv_id,
        message=text,
        metadata={
            "trace_id": trace_id,
            "source_application": event.source_application,
            "sender_display_name": event.sender_display_name,
            "is_group": event.is_group,
            "event_type": event.event_type,
            "reply_actions_available": _has_usable_reply_action(event.available_reply_actions),
            "suppress_empty_fallback": event.event_type == "notification_posted",
        },
    )

    try:
        agent_resp = orchestrator.handle_turn(normalized)
    except LLMProviderError as exc:
        db.rollback()
        reason = ReplyReasonCode(exc.error_category.value)
        stage = (
            BridgeEventStage.RETRYABLE_FAILURE.value
            if exc.retryable
            else BridgeEventStage.PERMANENT_FAILURE.value
        )
        metrics.inc("bridge_events_failed_total", reason_code=reason.value)
        logger.error(
            "AI provider failure during bridge event processing",
            extra={
                "extra_fields": {
                    "trace_id": trace_id,
                    "device_id": device.id[:8],
                    "conversation_ref": conv_ref,
                    "stage": stage,
                    "reason_code": reason.value,
                    "exception_type": exc.__class__.__name__,
                }
            },
        )
        try:
            SessionRepository(db).record_audit(
                event_type="bridge_ai_failure",
                status="failed",
                session_id=existing_session.id if existing_session else None,
                actor="bridge",
                detail_json={
                    "trace_id": trace_id,
                    "device_id": device.id,
                    "reason_code": reason.value,
                    "retryable": exc.retryable,
                },
            )
        except SQLAlchemyError:
            db.rollback()
        raise BridgeProcessingError(
            status_code=exc.status_code,
            trace_id=trace_id,
            reason_code=reason,
            processing_stage=stage,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        metrics.inc("database_operation_errors_total", operation="write")
        metrics.inc("bridge_events_failed_total", reason_code=ReplyReasonCode.DATABASE_WRITE_FAILED.value)
        logger.error(
            "Database failure during agent orchestrator turn",
            extra={
                "extra_fields": {
                    "trace_id": trace_id,
                    "device_id": device.id[:8],
                    "conversation_ref": conv_ref,
                    "reason_code": ReplyReasonCode.DATABASE_WRITE_FAILED.value,
                    "exception_type": exc.__class__.__name__,
                }
            },
        )
        raise BridgeProcessingError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            trace_id=trace_id,
            reason_code=ReplyReasonCode.DATABASE_WRITE_FAILED,
            processing_stage=BridgeEventStage.RETRYABLE_FAILURE.value,
            detail="Database error during orchestrator persistence.",
        ) from exc

    try:
        decision = _evaluate_reply_policy(
            db=db,
            device=device,
            event=event,
            conv_id=conv_id,
            text=text,
            agent_resp=agent_resp,
            settings=settings,
            agent_paused=agent_paused,
        )
    except SQLAlchemyError as exc:
        db.rollback()
        metrics.inc("database_operation_errors_total", operation="read")
        metrics.inc("bridge_events_failed_total", reason_code=ReplyReasonCode.DATABASE_READ_FAILED.value)
        raise BridgeProcessingError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            trace_id=trace_id,
            reason_code=ReplyReasonCode.DATABASE_READ_FAILED,
            processing_stage=BridgeEventStage.RETRYABLE_FAILURE.value,
            detail="Database read failed during reply policy evaluation.",
        ) from exc

    should_queue = decision.status == ReplyDecisionStatus.QUEUED and conv_id and agent_resp.reply
    stage = BridgeEventStage.REPLY_QUEUED.value if should_queue else BridgeEventStage.SKIPPED.value

    if (agent_resp.reply or "").strip():
        assistant_msg = db.get(MessageModel, agent_resp.message_id)
        if assistant_msg is not None and assistant_msg.role == "assistant":
            updated_meta = {
                **(assistant_msg.metadata_json or {}),
                "delivered_to_channel": bool(should_queue),
            }
            if not should_queue:
                updated_meta["skip_reason"] = decision.reason_code.value
            assistant_msg.metadata_json = updated_meta

    try:
        _, reply_row = bridge_repo.record_event_and_optional_reply(
            idempotency_key=idem_key,
            device_id=device.id,
            event_id=event.event_id,
            event_type=event.event_type,
            status="processed",
            session_id=agent_resp.session_id,
            trace_id=trace_id,
            processing_stage=stage,
            decision_status=decision.status.value,
            decision_reason_code=decision.reason_code.value,
            event_timestamp_utc=event.event_timestamp,
            reply_conversation_identifier=conv_id if should_queue else None,
            reply_text=agent_resp.reply if should_queue else None,
        )
    except IntegrityError:
        db.rollback()
        winner = bridge_repo.get_processed_event(idem_key)
        if winner is not None:
            return duplicate_builder(winner)
        raise BridgeProcessingError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            trace_id=trace_id,
            reason_code=ReplyReasonCode.DATABASE_WRITE_FAILED,
            processing_stage=BridgeEventStage.RETRYABLE_FAILURE.value,
            detail="Concurrent write conflict persisting bridge event.",
        )
    except SQLAlchemyError as exc:
        db.rollback()
        metrics.inc("database_operation_errors_total", operation="write")
        metrics.inc("bridge_events_failed_total", reason_code=ReplyReasonCode.DATABASE_WRITE_FAILED.value)
        logger.error(
            "Database write failed persisting bridge event / reply instruction",
            extra={
                "extra_fields": {
                    "trace_id": trace_id,
                    "device_id": device.id[:8],
                    "conversation_ref": conv_ref,
                    "reason_code": ReplyReasonCode.DATABASE_WRITE_FAILED.value,
                }
            },
        )
        raise BridgeProcessingError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            trace_id=trace_id,
            reason_code=ReplyReasonCode.DATABASE_WRITE_FAILED,
            processing_stage=BridgeEventStage.RETRYABLE_FAILURE.value,
            detail="Database write failed persisting event and reply instruction.",
        ) from exc

    elapsed = time.perf_counter() - started_at
    metrics.inc("bridge_events_processed_total", status="processed", reason_code=decision.reason_code.value)
    if reply_row is not None:
        metrics.inc("auto_reply_queued_total", status="queued", reason_code=decision.reason_code.value)
    else:
        metrics.inc("auto_reply_skipped_total", status="skipped", reason_code=decision.reason_code.value)
    metrics.observe_duration("event_processing_duration_seconds", elapsed, status=decision.status.value)

    logger.info(
        "Bridge event processed",
        extra={
            "extra_fields": {
                "trace_id": trace_id,
                "device_id": device.id[:8],
                "conversation_ref": conv_ref,
                "session_id": agent_resp.session_id,
                "stage": stage,
                "decision_status": decision.status.value,
                "reason_code": decision.reason_code.value,
                "reply_id": reply_row.id if reply_row else None,
                "duration_ms": round(elapsed * 1000, 1),
            }
        },
    )
    return BridgeEventAck(
        event_id=event.event_id,
        status="processed",
        trace_id=trace_id,
        processing_stage=stage,
        reply_decision=decision,
        session_id=agent_resp.session_id,
        agent_reply_preview=agent_resp.reply[:200] if agent_resp.reply else "",
        pending_reply_id=reply_row.id if reply_row else None,
        pending_reply_text=reply_row.reply_text if reply_row else None,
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
            trace_id=r.trace_id,
            event_id=r.event_id,
            lifecycle_state=r.status,
        )
        for r in rows
    ]


@bridge_router.post("/api/v1/bridge/replies/{reply_id}/outcome", tags=["bridge"])
def report_reply_outcome(
    reply_id: str,
    payload: ReplyOutcomeRequest,
    device: DeviceModel = Depends(require_device_auth),
    db: Session = Depends(get_db),
) -> dict[str, str | None]:
    """Record honest Android RemoteInput execution outcome with transition validation."""
    repo = BridgeRepository(db)
    try:
        updated = repo.update_reply_outcome(
            reply_id=reply_id,
            device_id=device.id,
            status=payload.status,
            failure_reason=payload.failure_reason,
        )
    except ReplyStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        metrics.inc("database_operation_errors_total", operation="write")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"detail": "Database write failed recording reply outcome.", "reason_code": "DATABASE_WRITE_FAILED"},
        ) from exc

    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reply instruction not found.")

    trace_id = updated.trace_id or payload.trace_id
    metrics.inc("auto_reply_dispatch_attempts_total", status=updated.status)
    if updated.status == ReplyInstructionLifecycle.EXPIRED.value:
        metrics.inc("auto_reply_execution_failures_total", reason_code=ReplyReasonCode.REMOTE_INPUT_EXPIRED.value)
    elif updated.status == ReplyInstructionLifecycle.FAILED.value:
        metrics.inc("auto_reply_execution_failures_total", reason_code=ReplyReasonCode.REPLY_EXECUTION_FAILED.value)

    SessionRepository(db).record_audit(
        event_type="bridge_reply_outcome",
        status=payload.status.lower(),
        session_id=updated.session_id,
        actor="bridge",
        detail_json={
            "trace_id": trace_id,
            "reply_id": reply_id,
            "lifecycle_state": updated.status,
            "device_id": device.id,
            "failure_reason": payload.failure_reason,
        },
    )
    logger.info(
        "Bridge reply outcome recorded",
        extra={
            "extra_fields": {
                "trace_id": trace_id,
                "reply_id": reply_id,
                "lifecycle_state": updated.status,
                "device_id": device.id[:8],
            }
        },
    )
    return {
        "reply_id": reply_id,
        "status": payload.status.lower(),
        "lifecycle_state": updated.status,
        "trace_id": trace_id,
    }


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
