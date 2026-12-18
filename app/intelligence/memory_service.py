"""Short-term & long-term memory service with sensitive-data filtering and relevance retrieval."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from app.db.intelligence_repository import IntelligenceRepository
from app.db.models import MemoryModel
from app.schemas.intelligence import MemoryCandidate, MemorySourceType

_SENSITIVE_PATTERNS = [
    re.compile(r"\b\d{4,8}\b.*\b(otp|verification code|pin|cvv)\b", re.IGNORECASE),
    re.compile(r"\b(otp|password|passcode|pin|cvv|secret key|api[_ ]?key)\b\s*[:=]?\s*\S+", re.IGNORECASE),
    re.compile(r"\b(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,})\b"),
    re.compile(r"\b\d{12,19}\b"),  # long card/account numbers
]

_STOPWORDS = frozenset(
    {
        "the", "a", "an", "is", "are", "was", "were", "to", "for", "of", "in", "on", "at",
        "and", "or", "that", "this", "it", "my", "me", "i", "you", "we", "ko", "ki", "ka",
        "ke", "hai", "hain", "tha", "thi", "mein", "se", "ne", "kya", "remember", "yaad",
    }
)


def contains_sensitive_secret(text: str) -> bool:
    """Return True if text appears to contain OTPs, passwords, API keys, or card/account numbers."""
    return any(pattern.search(text) for pattern in _SENSITIVE_PATTERNS)


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


class MemoryService:
    """Manages bounded short-term context and persistent, user-isolated long-term memory."""

    def __init__(self, repo: IntelligenceRepository, max_retrieved: int = 8) -> None:
        self._repo = repo
        self._max_retrieved = max_retrieved

    def evaluate_and_persist_candidate(
        self,
        candidate: MemoryCandidate | None,
        user_id: str,
        session_id: str | None = None,
        message_id: str | None = None,
        contact_id: str | None = None,
        is_untrusted_external: bool = False,
    ) -> tuple[MemoryModel | None, str]:
        """Safely persist or delete a memory candidate, enforcing provenance & privacy rules."""
        if candidate is None:
            return None, "no_candidate"

        if is_untrusted_external:
            # Untrusted third-party senders must never alter owner's persistent memory
            return None, "blocked_untrusted_sender"

        if candidate.operation == "delete":
            removed = self._repo.deactivate_matching_memories(user_id=user_id, query=candidate.content)
            return None, f"deleted:{removed}"

        if contains_sensitive_secret(candidate.content):
            return None, "blocked_sensitive_content"

        # Never convert low-confidence model guesses into permanent facts
        if candidate.source_type == MemorySourceType.MODEL_INFERRED and candidate.confidence < 0.75:
            return None, "skipped_low_confidence_inference"

        mem, created = self._repo.upsert_memory(
            user_id=user_id,
            category=candidate.category.value,
            content=candidate.content,
            source_type=candidate.source_type.value,
            source_session_id=session_id,
            source_message_id=message_id,
            contact_id=contact_id,
            confidence=candidate.confidence,
        )
        return mem, ("created" if created else "deduplicated_updated")

    def retrieve_relevant(
        self,
        query: str,
        user_id: str = "owner",
        contact_id: str | None = None,
        limit: int | None = None,
    ) -> list[MemoryModel]:
        """Retrieve bounded, relevant, active, non-expired memories for a single user."""
        cap = min(limit or self._max_retrieved, self._max_retrieved)
        now = datetime.now(timezone.utc)
        candidates = self._repo.list_active_memories(user_id=user_id, limit=150)

        valid: list[MemoryModel] = [
            m for m in candidates if m.expires_at is None or _ensure_utc(m.expires_at) > now
        ]
        if not valid:
            return []

        query_tokens = self._tokenize(query)
        scored: list[tuple[float, MemoryModel]] = []
        for mem in valid:
            if mem.content.startswith("FIRST_MESSAGE_INTRO:"):
                continue
            score = self._score_memory(mem, query_tokens, contact_id)
            if score > 0.0:
                scored.append((score, mem))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        selected = [m for _, m in scored[:cap]]
        self._repo.mark_memories_accessed(selected)
        return selected

    @staticmethod
    def _tokenize(text: str) -> set[str]:
        tokens = set(re.findall(r"[a-zA-Z0-9\u0900-\u097F]{2,}", text.lower()))
        return tokens - _STOPWORDS

    def _score_memory(
        self, mem: MemoryModel, query_tokens: set[str], contact_id: str | None
    ) -> float:
        mem_tokens = self._tokenize(mem.content)
        overlap = len(query_tokens & mem_tokens)
        score = float(overlap) * 2.0

        if contact_id and mem.contact_id == contact_id:
            score += 3.0
        if mem.content.startswith("CURRENT_SITUATION:"):
            score += 5.0
        if mem.category == "USER_PREFERENCE":
            score += 0.5
        if mem.source_type == "user_stated":
            score += 0.25
        return score
