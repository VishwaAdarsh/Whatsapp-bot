"""Repository layer decoupling database persistence from agent core."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.db.models import AuditLogModel, MessageModel, SessionModel


class SessionRepository:
    """Data access methods for sessions, messages, and audit logs."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def create_session(
        self,
        channel: str = "internal",
        external_user_id: str | None = None,
        title: str | None = None,
    ) -> SessionModel:
        session = SessionModel(
            channel=channel,
            external_user_id=external_user_id,
            title=title,
        )
        self._db.add(session)
        self._db.commit()
        self._db.refresh(session)
        return session

    def get_session(self, session_id: str) -> SessionModel | None:
        return self._db.get(SessionModel, session_id)

    def list_sessions(self, limit: int = 20) -> list[SessionModel]:
        stmt = select(SessionModel).order_by(desc(SessionModel.updated_at)).limit(limit)
        return list(self._db.scalars(stmt).all())

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        metadata_json: dict[str, Any] | None = None,
    ) -> MessageModel:
        msg = MessageModel(
            session_id=session_id,
            role=role,
            content=content,
            metadata_json=metadata_json,
        )
        self._db.add(msg)
        session = self._db.get(SessionModel, session_id)
        if session is not None:
            session.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(msg)
        return msg

    def get_recent_messages(self, session_id: str, limit: int = 20) -> list[MessageModel]:
        stmt = (
            select(MessageModel)
            .where(MessageModel.session_id == session_id)
            .order_by(desc(MessageModel.created_at))
            .limit(limit)
        )
        rows = list(self._db.scalars(stmt).all())
        rows.reverse()
        return rows

    def record_audit(
        self,
        event_type: str,
        status: str,
        session_id: str | None = None,
        actor: str = "orchestrator",
        detail_json: dict[str, Any] | None = None,
    ) -> AuditLogModel:
        entry = AuditLogModel(
            session_id=session_id,
            event_type=event_type,
            actor=actor,
            status=status,
            detail_json=detail_json,
        )
        self._db.add(entry)
        self._db.commit()
        self._db.refresh(entry)
        return entry
