"""End-to-end voice intelligence pipeline: validate -> temp store -> STT -> Phase 3 orchestrator -> optional TTS."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.orchestrator import AgentOrchestrator
from app.db.bridge_repository import BridgeRepository
from app.db.models import VoiceJobModel
from app.db.repository import SessionRepository
from app.schemas.agent import AgentResponse, NormalizedInput
from app.voice.audio_storage import AudioValidationError, TempAudioStore, validate_audio_payload
from app.voice.stt_base import SpeechToTextProvider, STTProviderError
from app.voice.tts_base import TextToSpeechProvider, TTSProviderError


@dataclass(frozen=True)
class VoicePipelineResult:
    job_id: str
    status: str  # "processed" | "duplicate"
    transcript: str
    detected_language: str | None
    transcript_confidence: float | None
    is_uncertain: bool
    session_id: str | None
    agent_reply: str | None
    proactive_suggestion: str | None
    tts_generated: bool
    tts_content_type: str | None = None
    audio_delivery_supported: bool = False


class VoicePipelineService:
    """Coordinates audio validation, temporary lifecycle, STT, Phase 3 intelligence, and optional TTS."""

    def __init__(
        self,
        db: Session,
        orchestrator: AgentOrchestrator,
        stt_provider: SpeechToTextProvider,
        temp_store: TempAudioStore,
        tts_provider: TextToSpeechProvider | None = None,
        max_file_bytes: int = 16 * 1024 * 1024,
        max_duration_seconds: float = 300.0,
    ) -> None:
        self._db = db
        self._orchestrator = orchestrator
        self._stt = stt_provider
        self._temp_store = temp_store
        self._tts = tts_provider
        self._max_file_bytes = max_file_bytes
        self._max_duration_seconds = max_duration_seconds

    def process_voice_note(
        self,
        device_id: str,
        user_id: str,
        filename: str,
        content_type: str | None,
        raw_bytes: bytes,
        idempotency_key: str | None = None,
        conversation_identifier: str | None = None,
        sender_display_name: str | None = None,
        is_external_sender: bool = True,
        generate_tts: bool = False,
        language_hint: str | None = None,
    ) -> VoicePipelineResult:
        """Process a voice note end-to-end with duplicate protection and guaranteed temp cleanup."""
        content_digest = hashlib.sha256(raw_bytes).hexdigest()[:32]
        effective_idem_key = idempotency_key or f"voice:{device_id}:{content_digest}"

        existing = self._db.scalars(
            select(VoiceJobModel).where(VoiceJobModel.idempotency_key == effective_idem_key)
        ).first()
        if existing is not None:
            return VoicePipelineResult(
                job_id=existing.id,
                status="duplicate",
                transcript=existing.transcript_text or "",
                detected_language=existing.detected_language,
                transcript_confidence=existing.transcript_confidence,
                is_uncertain=existing.is_uncertain,
                session_id=existing.session_id,
                agent_reply=None,
                proactive_suggestion=None,
                tts_generated=existing.tts_generated,
                audio_delivery_supported=False,
            )

        audit_repo = SessionRepository(self._db)
        try:
            validated = validate_audio_payload(
                raw_bytes=raw_bytes,
                content_type=content_type,
                max_bytes=self._max_file_bytes,
                max_duration_seconds=self._max_duration_seconds,
            )
        except AudioValidationError as exc:
            audit_repo.record_audit(
                event_type="voice_rejected",
                status="rejected",
                actor="bridge",
                detail_json={"device_id": device_id, "reason": str(exc)},
            )
            raise

        job = VoiceJobModel(
            device_id=device_id,
            user_id=user_id,
            idempotency_key=effective_idem_key,
            filename=filename or f"voice.{validated.codec}",
            mime_type=validated.mime_type,
            size_bytes=validated.size_bytes,
            duration_seconds=validated.duration_seconds,
            status="transcribing",
        )
        self._db.add(job)
        self._db.commit()
        self._db.refresh(job)

        try:
            with self._temp_store.temporary_file(validated.raw_bytes, suffix=f".{validated.codec}"):
                stt_res = self._stt.transcribe(
                    audio_bytes=validated.raw_bytes,
                    filename=job.filename,
                    codec=validated.codec,
                    language_hint=language_hint,
                )
        except STTProviderError as exc:
            job.status = "failed"
            job.error_detail = str(exc)[:255]
            self._db.commit()
            audit_repo.record_audit(
                event_type="voice_stt_failed",
                status="failed",
                actor="bridge",
                detail_json={"job_id": job.id, "error": str(exc)},
            )
            raise

        normalized_transcript = " ".join(stt_res.transcript.split())
        job.transcript_text = normalized_transcript
        job.detected_language = stt_res.detected_language
        job.transcript_confidence = stt_res.confidence
        job.is_uncertain = stt_res.is_uncertain

        if stt_res.is_uncertain and not normalized_transcript:
            job.status = "processed"
            self._db.commit()
            return VoicePipelineResult(
                job_id=job.id,
                status="processed",
                transcript="",
                detected_language=stt_res.detected_language,
                transcript_confidence=stt_res.confidence,
                is_uncertain=True,
                session_id=None,
                agent_reply="I could not clearly hear or transcribe this voice message. Please share a clearer recording or type it.",
                proactive_suggestion=None,
                tts_generated=False,
                audio_delivery_supported=False,
            )

        bridge_repo = BridgeRepository(self._db)
        conv_id = conversation_identifier or sender_display_name
        channel = "whatsapp_android" if is_external_sender else "internal"
        existing_session = (
            bridge_repo.find_latest_session_for_conversation(channel, conv_id) if conv_id else None
        )

        prompt_text = (
            f"[Uncertain voice transcription] {normalized_transcript}"
            if stt_res.is_uncertain
            else normalized_transcript
        )
        agent_resp: AgentResponse = self._orchestrator.handle_turn(
            NormalizedInput(
                session_id=existing_session.id if existing_session else None,
                user_id=user_id,
                channel=channel,
                external_user_id=conv_id,
                message=prompt_text,
                metadata={
                    "input_modality": "voice",
                    "untrusted_external": is_external_sender,
                    "sender_display_name": sender_display_name,
                    "detected_language": stt_res.detected_language,
                    "transcript_uncertain": stt_res.is_uncertain,
                },
            )
        )

        tts_generated = False
        tts_content_type: str | None = None
        if generate_tts and self._tts is not None and agent_resp.reply:
            try:
                tts_res = self._tts.synthesize(
                    text=agent_resp.reply,
                    language_code=stt_res.detected_language or "en-IN",
                )
                self._temp_store.save_ephemeral(tts_res.audio_bytes, suffix=f".{tts_res.codec}")
                tts_generated = True
                tts_content_type = tts_res.content_type
            except TTSProviderError:
                # Non-fatal: always retain text response if TTS fails
                tts_generated = False

        job.session_id = agent_resp.session_id
        job.tts_generated = tts_generated
        job.status = "processed"
        self._db.commit()

        audit_repo.record_audit(
            event_type="voice_processed",
            status="success",
            session_id=agent_resp.session_id,
            actor="bridge",
            detail_json={
                "job_id": job.id,
                "device_id": device_id,
                "detected_language": stt_res.detected_language,
                "is_uncertain": stt_res.is_uncertain,
                "tts_generated": tts_generated,
            },
        )

        return VoicePipelineResult(
            job_id=job.id,
            status="processed",
            transcript=normalized_transcript,
            detected_language=stt_res.detected_language,
            transcript_confidence=stt_res.confidence,
            is_uncertain=stt_res.is_uncertain,
            session_id=agent_resp.session_id,
            agent_reply=agent_resp.reply,
            proactive_suggestion=agent_resp.proactive_suggestion,
            tts_generated=tts_generated,
            tts_content_type=tts_content_type,
            audio_delivery_supported=False,
        )
