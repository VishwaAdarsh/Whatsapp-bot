"""Repository for Phase 2 device pairing, authentication, idempotency, and reply instructions."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.db.models import (
    DeviceModel,
    PairingCodeModel,
    ProcessedEventModel,
    ReplyInstructionModel,
    SessionModel,
)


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
    ) -> ProcessedEventModel:
        entry = ProcessedEventModel(
            idempotency_key=idempotency_key,
            device_id=device_id,
            event_type=event_type,
            status=status,
            session_id=session_id,
        )
        self._db.add(entry)
        self._db.commit()
        self._db.refresh(entry)
        return entry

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
                ReplyInstructionModel.status == "pending",
            )
            .order_by(ReplyInstructionModel.created_at)
            .limit(limit)
        )
        return list(self._db.scalars(stmt).all())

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
        reply.status = status
        reply.failure_reason = failure_reason
        reply.updated_at = _utcnow()
        self._db.commit()
        self._db.refresh(reply)
        return reply
