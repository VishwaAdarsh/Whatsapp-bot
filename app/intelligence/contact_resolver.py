"""Contact resolution against manually authorized contact records."""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ContactModel
from app.schemas.intelligence import ContactCandidateOut, ContactResolutionResult


class ContactResolver:
    """Resolves referenced contact names safely without inventing identities or numbers."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def resolve(self, name_query: str | None, user_id: str = "owner") -> ContactResolutionResult:
        if not name_query or not name_query.strip():
            return ContactResolutionResult(status="not_applicable")

        query_norm = name_query.strip().lower()
        stmt = select(ContactModel).where(
            ContactModel.user_id == user_id,
            ContactModel.is_authorized.is_(True),
        )
        contacts = list(self._db.scalars(stmt).all())

        scored: list[ContactCandidateOut] = []
        for contact in contacts:
            score = self._score_match(query_norm, contact)
            if score > 0.0:
                scored.append(
                    ContactCandidateOut(
                        id=contact.id,
                        display_name=contact.display_name,
                        relationship_label=contact.relationship_label,
                        phone_e164=contact.phone_e164,
                        match_score=score,
                    )
                )

        scored.sort(key=lambda c: c.match_score, reverse=True)

        if not scored:
            return ContactResolutionResult(
                status="unresolved",
                query=name_query,
                confidence=0.0,
                clarification_prompt=(
                    f"No authorized contact found matching '{name_query}'. "
                    "Please clarify or add the contact record first."
                ),
            )

        top_score = scored[0].match_score
        top_matches = [c for c in scored if abs(c.match_score - top_score) < 0.05]
        if len(top_matches) > 1:
            names = ", ".join(
                f"{c.display_name}" + (f" ({c.relationship_label})" if c.relationship_label else "")
                for c in top_matches
            )
            return ContactResolutionResult(
                status="ambiguous",
                query=name_query,
                confidence=top_score * 0.6,
                candidates=top_matches,
                clarification_prompt=f"Multiple contacts match '{name_query}': {names}. Which one did you mean?",
            )

        return ContactResolutionResult(
            status="resolved",
            query=name_query,
            confidence=top_score,
            resolved_contact=scored[0],
            candidates=scored,
        )

    @staticmethod
    def _digits(value: str | None) -> str:
        return re.sub(r"\D", "", value or "")

    @classmethod
    def _score_match(cls, query_norm: str, contact: ContactModel) -> float:
        query_digits = cls._digits(query_norm)
        phone_digits = cls._digits(contact.phone_e164)
        if len(query_digits) >= 10 and len(phone_digits) >= 10:
            if query_digits == phone_digits or query_digits[-10:] == phone_digits[-10:]:
                return 1.0
        if contact.normalized_name == query_norm:
            return 1.0
        aliases = [a.strip().lower() for a in (contact.aliases_json or [])]
        if query_norm in aliases:
            return 0.95
        name_tokens = contact.normalized_name.split()
        if query_norm in name_tokens:
            return 0.9
        if len(query_norm) >= 2 and (
            contact.normalized_name.startswith(query_norm)
            or any(t.startswith(query_norm) for t in name_tokens)
        ):
            return 0.75
        return 0.0
