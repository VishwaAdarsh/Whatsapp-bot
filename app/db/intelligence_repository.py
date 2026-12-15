"""Repository for Phase 3 contacts, long-term memories, and short-term working state."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.db.models import ContactModel, MemoryModel, SessionModel


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def compute_content_hash(content: str) -> str:
    normalized = " ".join(content.strip().lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class IntelligenceRepository:
    """User-isolated data access for contacts, memories, and session working state."""

    def __init__(self, db: Session) -> None:
        self._db = db

    # --- Contacts ---
    def create_contact(
        self,
        display_name: str,
        user_id: str = "owner",
        aliases: list[str] | None = None,
        phone_e164: str | None = None,
        relationship_label: str | None = None,
        notes: str | None = None,
        auto_reply_enabled: bool = False,
    ) -> ContactModel:
        contact = ContactModel(
            user_id=user_id,
            display_name=display_name.strip(),
            normalized_name=display_name.strip().lower(),
            aliases_json=aliases or [],
            phone_e164=phone_e164,
            relationship_label=relationship_label,
            notes=notes,
            is_authorized=True,
            auto_reply_enabled=auto_reply_enabled,
        )
        self._db.add(contact)
        self._db.commit()
        self._db.refresh(contact)
        return contact

    def set_contact_auto_reply(
        self, contact_id: str, enabled: bool, user_id: str = "owner"
    ) -> ContactModel | None:
        contact = self._db.get(ContactModel, contact_id)
        if contact is None or contact.user_id != user_id:
            return None
        contact.auto_reply_enabled = enabled
        contact.updated_at = _utcnow()
        self._db.commit()
        self._db.refresh(contact)
        return contact

    def list_contacts(self, user_id: str = "owner") -> list[ContactModel]:
        stmt = (
            select(ContactModel)
            .where(ContactModel.user_id == user_id, ContactModel.is_authorized.is_(True))
            .order_by(ContactModel.display_name)
        )
        return list(self._db.scalars(stmt).all())

    # --- Short-term working memory on SessionModel ---
    def update_session_working_memory(
        self,
        session_id: str,
        unresolved_question: str | None = None,
        active_topic: str | None = None,
    ) -> None:
        session = self._db.get(SessionModel, session_id)
        if session is None:
            return
        session.unresolved_question = unresolved_question
        session.active_topic = active_topic
        session.updated_at = _utcnow()
        self._db.commit()

    # --- Long-term memories ---
    def upsert_memory(
        self,
        user_id: str,
        category: str,
        content: str,
        source_type: str = "user_stated",
        source_session_id: str | None = None,
        source_message_id: str | None = None,
        contact_id: str | None = None,
        confidence: float = 1.0,
        retention_policy: str = "persistent",
        expires_at: datetime | None = None,
    ) -> tuple[MemoryModel, bool]:
        """Insert or update deduplicated memory. Returns (memory, created_new)."""
        content_clean = content.strip()
        c_hash = compute_content_hash(content_clean)
        stmt = select(MemoryModel).where(
            MemoryModel.user_id == user_id,
            MemoryModel.category == category,
            MemoryModel.content_hash == c_hash,
        )
        existing = self._db.scalars(stmt).first()
        now = _utcnow()

        if existing is not None:
            existing.is_active = True
            existing.confidence = max(existing.confidence, confidence)
            existing.source_type = source_type if source_type == "user_stated" else existing.source_type
            existing.updated_at = now
            if contact_id and not existing.contact_id:
                existing.contact_id = contact_id
            self._db.commit()
            self._db.refresh(existing)
            return existing, False

        mem = MemoryModel(
            user_id=user_id,
            category=category,
            content=content_clean,
            content_hash=c_hash,
            source_type=source_type,
            source_session_id=source_session_id,
            source_message_id=source_message_id,
            contact_id=contact_id,
            confidence=confidence,
            is_active=True,
            retention_policy=retention_policy,
            expires_at=expires_at,
        )
        self._db.add(mem)
        self._db.commit()
        self._db.refresh(mem)
        return mem, True

    def list_active_memories(self, user_id: str = "owner", limit: int = 100) -> list[MemoryModel]:
        stmt = (
            select(MemoryModel)
            .where(MemoryModel.user_id == user_id, MemoryModel.is_active.is_(True))
            .order_by(desc(MemoryModel.updated_at))
            .limit(limit)
        )
        return list(self._db.scalars(stmt).all())

    def update_memory_content(
        self, memory_id: str, user_id: str, new_content: str
    ) -> MemoryModel | None:
        mem = self._db.get(MemoryModel, memory_id)
        if mem is None or mem.user_id != user_id or not mem.is_active:
            return None
        mem.content = new_content.strip()
        mem.content_hash = compute_content_hash(mem.content)
        mem.source_type = "user_stated"
        mem.confidence = 1.0
        mem.updated_at = _utcnow()
        self._db.commit()
        self._db.refresh(mem)
        return mem

    def deactivate_memory(self, memory_id: str, user_id: str) -> bool:
        mem = self._db.get(MemoryModel, memory_id)
        if mem is None or mem.user_id != user_id:
            return False
        mem.is_active = False
        mem.updated_at = _utcnow()
        self._db.commit()
        return True

    def deactivate_matching_memories(self, user_id: str, query: str) -> int:
        tokens = [t for t in query.lower().split() if len(t) >= 3]
        if not tokens:
            return 0
        active = self.list_active_memories(user_id=user_id, limit=200)
        count = 0
        for mem in active:
            lower = mem.content.lower()
            if any(tok in lower for tok in tokens):
                mem.is_active = False
                mem.updated_at = _utcnow()
                count += 1
        if count:
            self._db.commit()
        return count

    def mark_memories_accessed(self, memories: list[MemoryModel]) -> None:
        if not memories:
            return
        now = _utcnow()
        for mem in memories:
            mem.last_accessed_at = now
        self._db.commit()
