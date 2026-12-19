"""Repository for Phase 2 device pairing, authentication, idempotency, and reply instructions."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.db.models import (
    DeviceModel,
    PairingCodeModel,
    ProcessedEventModel,
    ReplyInstructionModel,
    SessionModel,
)
from app.schemas.bridge import ReplyInstructionLifecycle

_DELIVERABLE_REPLY_STATES = (
    "pending",
    ReplyInstructionLifecycle.CREATED.value,
    ReplyInstructionLifecycle.AVAILABLE.value,
)

_TERMINAL_REPLY_STATES = frozenset(
    {
        ReplyInstructionLifecycle.DISPATCHED.value,
        ReplyInstructionLifecycle.EXPIRED.value,
        ReplyInstructionLifecycle.CANCELLED.value,
    }
)

_OUTCOME_STATUS_MAP: dict[str, str] = {
    "accepted": ReplyInstructionLifecycle.DISPATCHED.value,
    "dispatched": ReplyInstructionLifecycle.DISPATCHED.value,
    "dispatching": ReplyInstructionLifecycle.DISPATCHING.value,
    "dispatch_attempted": ReplyInstructionLifecycle.DISPATCHING.value,
    "expired": ReplyInstructionLifecycle.EXPIRED.value,
    "failed": ReplyInstructionLifecycle.FAILED.value,
    "cancelled": ReplyInstructionLifecycle.CANCELLED.value,
}

_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset(
        {
            ReplyInstructionLifecycle.AVAILABLE.value,
            ReplyInstructionLifecycle.DISPATCHING.value,
            ReplyInstructionLifecycle.DISPATCHED.value,
            ReplyInstructionLifecycle.EXPIRED.value,
            ReplyInstructionLifecycle.FAILED.value,
            ReplyInstructionLifecycle.CANCELLED.value,
        }
    ),
    ReplyInstructionLifecycle.CREATED.value: frozenset(
        {
            ReplyInstructionLifecycle.AVAILABLE.value,
            ReplyInstructionLifecycle.DISPATCHING.value,
            ReplyInstructionLifecycle.DISPATCHED.value,
            ReplyInstructionLifecycle.EXPIRED.value,
            ReplyInstructionLifecycle.FAILED.value,
            ReplyInstructionLifecycle.CANCELLED.value,
        }
    ),
    ReplyInstructionLifecycle.AVAILABLE.value: frozenset(
        {
            ReplyInstructionLifecycle.DISPATCHING.value,
            ReplyInstructionLifecycle.DISPATCHED.value,
            ReplyInstructionLifecycle.EXPIRED.value,
            ReplyInstructionLifecycle.FAILED.value,
            ReplyInstructionLifecycle.CANCELLED.value,
        }
    ),
    ReplyInstructionLifecycle.DISPATCHING.value: frozenset(
        {
            ReplyInstructionLifecycle.DISPATCHED.value,
            ReplyInstructionLifecycle.EXPIRED.value,
            ReplyInstructionLifecycle.FAILED.value,
            ReplyInstructionLifecycle.CANCELLED.value,
            ReplyInstructionLifecycle.AVAILABLE.value,
        }
    ),
    ReplyInstructionLifecycle.FAILED.value: frozenset(
        {
            ReplyInstructionLifecycle.AVAILABLE.value,
            ReplyInstructionLifecycle.DISPATCHING.value,
            ReplyInstructionLifecycle.DISPATCHED.value,
            ReplyInstructionLifecycle.EXPIRED.value,
            ReplyInstructionLifecycle.CANCELLED.value,
        }
    ),
}


class ReplyStateTransitionError(ValueError):
    """Raised when an invalid reply instruction lifecycle transition is attempted."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def hash_secret(raw: str) -> str:
    """Return SHA-256 hex digest of a pairing code or device token."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class BridgeRepository:
    """Data access for device enrollment, bridge events, and reply instructions."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def create_pairing_code(self, device_name: str, ttl_minutes: int = 10) -> tuple[str, PairingCodeModel]:
        raw_code = secrets.token_urlsafe(6).upper()[:8]
        record = PairingCodeModel(
            code_hash=hash_secret(raw_code),
            device_name=device_name,
            expires_at=_utcnow() + timedelta(minutes=ttl_minutes),
        )
        self._db.add(record)
        self._db.commit()
        self._db.refresh(record)
        return raw_code, record

    def consume_pairing_code(
        self,
        raw_code: str,
        device_name: str,
        platform: str,
        os_version: str | None,
        app_version: str | None,
    ) -> tuple[DeviceModel, str] | None:
        code_hash = hash_secret(raw_code.strip().upper())
        stmt = select(PairingCodeModel).where(PairingCodeModel.code_hash == code_hash)
        pairing = self._db.scalars(stmt).first()
        now = _utcnow()
        if pairing is None or pairing.used_at is not None or _ensure_utc(pairing.expires_at) < now:
            return None

        pairing.used_at = now
        raw_token = secrets.token_urlsafe(32)
        device = DeviceModel(
            device_name=device_name or pairing.device_name,
            platform=platform,
            os_version=os_version,
            app_version=app_version,
            token_hash=hash_secret(raw_token),
            is_active=True,
            is_paused=False,
            last_seen_at=now,
        )
        self._db.add(device)
        self._db.commit()
        self._db.refresh(device)
        return device, raw_token

    def get_device(self, device_id: str) -> DeviceModel | None:
        return self._db.get(DeviceModel, device_id)

    def touch_device(self, device: DeviceModel) -> None:
        now = _utcnow()
        if device.last_seen_at is not None and (now - _ensure_utc(device.last_seen_at)) < timedelta(seconds=60):
            return
        device.last_seen_at = now
        self._db.commit()

    def set_device_paused(self, device: DeviceModel, paused: bool) -> DeviceModel:
        device.is_paused = paused
        device.last_seen_at = _utcnow()
        self._db.commit()
        self._db.refresh(device)
        return device

    def rotate_device_token(self, device: DeviceModel) -> str:
        raw_token = secrets.token_urlsafe(32)
        device.token_hash = hash_secret(raw_token)
        device.last_seen_at = _utcnow()
        self._db.commit()
        return raw_token

    def revoke_device(self, device_id: str) -> DeviceModel | None:
        device = self._db.get(DeviceModel, device_id)
        if device is None:
            return None
        device.is_active = False
        device.revoked_at = _utcnow()
        self._db.commit()
        self._db.refresh(device)
        return device

    def get_processed_event(self, idempotency_key: str) -> ProcessedEventModel | None:
        return self._db.get(ProcessedEventModel, idempotency_key)

    def record_processed_event(
        self,
        idempotency_key: str,
        device_id: str,
        event_type: str,
        status: str,
        session_id: str | None = None,
        trace_id: str | None = None,
        processing_stage: str | None = None,
        decision_status: str | None = None,
        decision_reason_code: str | None = None,
        event_timestamp_utc: datetime | None = None,
    ) -> ProcessedEventModel:
        entry = ProcessedEventModel(
            idempotency_key=idempotency_key,
            device_id=device_id,
            event_type=event_type,
            status=status,
            session_id=session_id,
            trace_id=trace_id,
            processing_stage=processing_stage,
            decision_status=decision_status,
            decision_reason_code=decision_reason_code,
            event_timestamp_utc=_ensure_utc(event_timestamp_utc) if event_timestamp_utc is not None else None,
            updated_at=_utcnow(),
        )
        self._db.add(entry)
        self._db.commit()
        self._db.refresh(entry)
        return entry

    def record_event_and_optional_reply(
        self,
        *,
        idempotency_key: str,
        device_id: str,
        event_id: str,
        event_type: str,
        status: str,
        session_id: str | None,
        trace_id: str,
        processing_stage: str,
        decision_status: str,
        decision_reason_code: str,
        event_timestamp_utc: datetime | None = None,
        reply_conversation_identifier: str | None = None,
        reply_text: str | None = None,
    ) -> tuple[ProcessedEventModel, ReplyInstructionModel | None]:
        """Atomically persist ProcessedEventModel and optional ReplyInstructionModel in one commit."""
        now = _utcnow()
        evt_entry = ProcessedEventModel(
            idempotency_key=idempotency_key,
            device_id=device_id,
            event_type=event_type,
            status=status,
            session_id=session_id,
            trace_id=trace_id,
            processing_stage=processing_stage,
            decision_status=decision_status,
            decision_reason_code=decision_reason_code,
            event_timestamp_utc=_ensure_utc(event_timestamp_utc) if event_timestamp_utc is not None else None,
            updated_at=now,
        )
        self._db.add(evt_entry)

        reply_row: ReplyInstructionModel | None = None
        if reply_conversation_identifier and reply_text:
            reply_row = ReplyInstructionModel(
                device_id=device_id,
                session_id=session_id,
                trace_id=trace_id,
                event_id=event_id,
                conversation_identifier=reply_conversation_identifier,
                reply_text=reply_text[:2000],
                status=ReplyInstructionLifecycle.AVAILABLE.value,
            )
            self._db.add(reply_row)

        self._db.commit()
        self._db.refresh(evt_entry)
        if reply_row is not None:
            self._db.refresh(reply_row)
        return evt_entry, reply_row

    def find_recoverable_reply_for_event(
        self,
        device_id: str,
        event_id: str,
        session_id: str | None = None,
    ) -> ReplyInstructionModel | None:
        """Find an unexecuted deliverable reply instruction on duplicate event retry."""
        by_event = self._db.scalars(
            select(ReplyInstructionModel)
            .where(
                ReplyInstructionModel.device_id == device_id,
                ReplyInstructionModel.event_id == event_id,
                ReplyInstructionModel.status.in_(_DELIVERABLE_REPLY_STATES),
            )
            .order_by(desc(ReplyInstructionModel.created_at))
            .limit(1)
        ).first()
        if by_event is not None:
            return by_event
        if not session_id:
            return None
        cutoff = _utcnow() - timedelta(minutes=15)
        return self._db.scalars(
            select(ReplyInstructionModel)
            .where(
                ReplyInstructionModel.device_id == device_id,
                ReplyInstructionModel.session_id == session_id,
                ReplyInstructionModel.status.in_(_DELIVERABLE_REPLY_STATES),
                ReplyInstructionModel.created_at >= cutoff,
            )
            .order_by(desc(ReplyInstructionModel.created_at))
            .limit(1)
        ).first()

    def find_latest_session_for_conversation(
        self, channel: str, conversation_identifier: str
    ) -> SessionModel | None:
        stmt = (
            select(SessionModel)
            .where(
                SessionModel.channel == channel,
                SessionModel.external_user_id == conversation_identifier,
            )
            .order_by(desc(SessionModel.updated_at))
            .limit(1)
        )
        return self._db.scalars(stmt).first()

    def list_pending_replies(self, device_id: str, limit: int = 10) -> list[ReplyInstructionModel]:
        stmt = (
            select(ReplyInstructionModel)
            .where(
                ReplyInstructionModel.device_id == device_id,
                ReplyInstructionModel.status.in_(_DELIVERABLE_REPLY_STATES),
            )
            .order_by(ReplyInstructionModel.created_at)
            .limit(limit)
        )
        return list(self._db.scalars(stmt).all())

    def count_pending_replies(self) -> int:
        val = self._db.scalar(
            select(func.count(ReplyInstructionModel.id)).where(
                ReplyInstructionModel.status.in_(_DELIVERABLE_REPLY_STATES)
            )
        )
        return int(val or 0)

    def update_reply_outcome(
        self,
        reply_id: str,
        device_id: str,
        status: str,
        failure_reason: str | None = None,
    ) -> ReplyInstructionModel | None:
        reply = self._db.get(ReplyInstructionModel, reply_id)
        if reply is None or reply.device_id != device_id:
            return None

        normalized_target = _OUTCOME_STATUS_MAP.get(status.strip().lower(), status.strip().upper())
        current_state = reply.status
        if current_state != normalized_target:
            allowed = _ALLOWED_TRANSITIONS.get(current_state, frozenset())
            if normalized_target not in allowed:
                raise ReplyStateTransitionError(
                    f"Cannot transition reply from '{current_state}' to '{normalized_target}'."
                )

        now = _utcnow()
        reply.status = normalized_target
        reply.failure_reason = failure_reason
        reply.updated_at = now

        if reply.event_id:
            evt_row = self.get_processed_event(f"{device_id}:{reply.event_id}")
            if evt_row is not None:
                if normalized_target == ReplyInstructionLifecycle.DISPATCHED.value:
                    evt_row.processing_stage = "DISPATCHED"
                elif normalized_target == ReplyInstructionLifecycle.DISPATCHING.value:
                    evt_row.processing_stage = "ANDROID_DISPATCH_ATTEMPTED"
                elif normalized_target in _TERMINAL_REPLY_STATES:
                    evt_row.processing_stage = "PERMANENT_FAILURE"
                else:
                    evt_row.processing_stage = "RETRYABLE_FAILURE"
                evt_row.updated_at = now

        self._db.commit()
        self._db.refresh(reply)
        return reply
