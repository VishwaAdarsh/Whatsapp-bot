"""Admin Knowledge & Situation management routes and console UI."""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from pypdf import PdfReader
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_api_token
from app.db.intelligence_repository import IntelligenceRepository
from app.db.models import ProductivityPreferenceModel, SessionModel
from app.db.repository import SessionRepository
from app.intelligence.memory_service import contains_sensitive_secret
from app.schemas.intelligence import ContactOut, MemoryCategory, MemoryOut, MemorySourceType

admin_router = APIRouter()

_ADMIN_UI_PATH = Path(__file__).with_name("admin_ui.html")
_MAX_PDF_BYTES = 10 * 1024 * 1024  # 10 MB
_SITUATION_PREFIX = "CURRENT_SITUATION:"
_WELCOME_PREFIX = "FIRST_MESSAGE_INTRO:"


class SituationIn(BaseModel):
    """Owner's live situation update for assistant replies."""

    situation: str = Field(..., min_length=1, max_length=2000)
    expires_in_hours: int | None = Field(default=None, ge=1, le=720)


class WelcomeIntroIn(BaseModel):
    """Exact first-message welcome text sent automatically on every new chat."""

    intro_text: str = Field(..., min_length=1, max_length=2000)


class TextKnowledgeIn(BaseModel):
    """Plain-text knowledge/FAQ upload."""

    title: str = Field(default="Owner Notes", min_length=1, max_length=120)
    text: str = Field(..., min_length=1, max_length=50000)


class AdminKnowledgeAck(BaseModel):
    """Result of saving situation or chunked knowledge."""

    status: str
    chunks_saved: int
    memory_ids: list[str]


class AdminOverviewOut(BaseModel):
    """Snapshot for the Admin Console."""

    agent_paused: bool
    welcome_intro: MemoryOut | None = None
    current_situation: MemoryOut | None = None
    memories: list[MemoryOut]
    contacts: list[ContactOut]


def _chunk_text(raw: str, max_chars: int = 700, overlap: int = 100) -> list[str]:
    """Split text into bounded chunks preserving paragraph/word boundaries."""
    cleaned = " ".join(raw.split())
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]
    chunks: list[str] = []
    start = 0
    while start < len(cleaned):
        end = min(start + max_chars, len(cleaned))
        if end < len(cleaned):
            space_idx = cleaned.rfind(" ", start + max_chars // 2, end)
            if space_idx > start:
                end = space_idx
        chunk = cleaned[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(cleaned):
            break
        start = max(end - overlap, start + 1)
    return chunks


def _deactivate_prefixed(repo: IntelligenceRepository, prefix: str, user_id: str = "owner") -> None:
    for mem in repo.list_active_memories(user_id=user_id, limit=200):
        if mem.content.startswith(prefix):
            repo.deactivate_memory(mem.id, user_id=user_id)


async def _read_validated_pdf_text(file: UploadFile) -> tuple[str, str, int]:
    """Validate an uploaded PDF, extract readable text, and guard against secrets."""
    filename = (file.filename or "document.pdf").strip()
    if not filename.lower().endswith(".pdf") and (file.content_type or "") != "application/pdf":
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only PDF files (.pdf) are supported.",
        )

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded PDF is empty.")
    if len(raw) > _MAX_PDF_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="PDF file exceeds 10 MB limit.",
        )

    try:
        reader = PdfReader(io.BytesIO(raw))
        extracted_pages = [page.extract_text() or "" for page in reader.pages]
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unable to parse PDF: {exc.__class__.__name__}",
        ) from exc

    full_text = "\n".join(extracted_pages).strip()
    if not full_text:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No readable text found in PDF (scanned image PDFs are not supported).",
        )
    if contains_sensitive_secret(full_text):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="PDF contains sensitive secrets (OTP/password/API key) and was rejected.",
        )
    return full_text, filename, len(reader.pages)


@admin_router.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def admin_console_page() -> HTMLResponse:
    """Serve the lightweight token-gated Admin Knowledge & Situation Console."""
    html = _ADMIN_UI_PATH.read_text(encoding="utf-8")
    return HTMLResponse(content=html)


def _to_memory_out(m) -> MemoryOut:
    return MemoryOut(
        id=m.id,
        user_id=m.user_id,
        category=MemoryCategory(m.category),
        content=m.content,
        source_type=MemorySourceType(m.source_type),
        confidence=m.confidence,
        is_active=m.is_active,
        contact_id=m.contact_id,
        created_at=m.created_at,
        updated_at=m.updated_at,
        last_accessed_at=m.last_accessed_at,
    )


def _to_contact_out(c) -> ContactOut:
    return ContactOut(
        id=c.id,
        user_id=c.user_id,
        display_name=c.display_name,
        aliases=c.aliases_json or [],
        phone_e164=c.phone_e164,
        relationship_label=c.relationship_label,
        notes=c.notes,
        auto_reply_enabled=c.auto_reply_enabled,
        created_at=c.created_at,
    )


@admin_router.get(
    "/api/v1/admin/overview",
    response_model=AdminOverviewOut,
    dependencies=[Depends(require_api_token)],
    tags=["admin"],
)
def get_admin_overview(
    user_id: str = "owner",
    db: Session = Depends(get_db),
) -> AdminOverviewOut:
    """Return current situation, knowledge/memories, contacts, and pause status."""
    intel_repo = IntelligenceRepository(db)
    pref = db.get(ProductivityPreferenceModel, user_id)
    memories = intel_repo.list_active_memories(user_id=user_id, limit=100)
    welcome_intro = next((m for m in memories if m.content.startswith(_WELCOME_PREFIX)), None)
    current_sit = next((m for m in memories if m.content.startswith(_SITUATION_PREFIX)), None)
    contacts = intel_repo.list_contacts(user_id=user_id)
    return AdminOverviewOut(
        agent_paused=pref.agent_paused if pref else False,
        welcome_intro=_to_memory_out(welcome_intro) if welcome_intro else None,
        current_situation=_to_memory_out(current_sit) if current_sit else None,
        memories=[_to_memory_out(m) for m in memories],
        contacts=[_to_contact_out(c) for c in contacts],
    )


@admin_router.post(
    "/api/v1/admin/welcome-intro",
    response_model=AdminKnowledgeAck,
    dependencies=[Depends(require_api_token)],
    tags=["admin"],
)
def set_welcome_intro(
    payload: WelcomeIntroIn,
    user_id: str = "owner",
    db: Session = Depends(get_db),
) -> AdminKnowledgeAck:
    """Set exact first-message welcome text sent automatically on every new chat."""
    text = payload.intro_text.strip()
    if contains_sensitive_secret(text):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Welcome intro cannot contain OTPs, passwords, or API secrets.",
        )
    intel_repo = IntelligenceRepository(db)
    _deactivate_prefixed(intel_repo, _WELCOME_PREFIX, user_id=user_id)
    mem, _ = intel_repo.upsert_memory(
        user_id=user_id,
        category=MemoryCategory.USER_PREFERENCE.value,
        content=f"{_WELCOME_PREFIX}\n{text}",
        source_type=MemorySourceType.USER_STATED.value,
        confidence=1.0,
    )
    SessionRepository(db).record_audit(
        event_type="admin_welcome_intro_updated",
        status="success",
        actor="admin",
        detail_json={"memory_id": mem.id, "chars": len(text)},
    )
    return AdminKnowledgeAck(status="updated", chunks_saved=1, memory_ids=[mem.id])


@admin_router.post(
    "/api/v1/admin/welcome-intro/pdf",
    response_model=AdminKnowledgeAck,
    dependencies=[Depends(require_api_token)],
    tags=["admin"],
)
async def upload_welcome_intro_pdf(
    file: UploadFile = File(...),
    user_id: str = "owner",
    db: Session = Depends(get_db),
) -> AdminKnowledgeAck:
    """Parse a PDF and use its content as the automatic First-Message Welcome Intro."""
    full_text, filename, pages = await _read_validated_pdf_text(file)
    intro_text = "\n".join(line.strip() for line in full_text.splitlines() if line.strip())[:1900]
    intel_repo = IntelligenceRepository(db)
    _deactivate_prefixed(intel_repo, _WELCOME_PREFIX, user_id=user_id)
    mem, _ = intel_repo.upsert_memory(
        user_id=user_id,
        category=MemoryCategory.USER_PREFERENCE.value,
        content=f"{_WELCOME_PREFIX}\n{intro_text}",
        source_type=MemorySourceType.USER_STATED.value,
        confidence=1.0,
    )
    SessionRepository(db).record_audit(
        event_type="admin_welcome_intro_pdf_uploaded",
        status="success",
        actor="admin",
        detail_json={"filename": filename, "pages": pages, "memory_id": mem.id},
    )
    return AdminKnowledgeAck(status="updated", chunks_saved=1, memory_ids=[mem.id])


@admin_router.delete(
    "/api/v1/admin/welcome-intro",
    dependencies=[Depends(require_api_token)],
    tags=["admin"],
)
def clear_welcome_intro(
    user_id: str = "owner",
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Clear the custom First-Message Welcome Intro."""
    intel_repo = IntelligenceRepository(db)
    _deactivate_prefixed(intel_repo, _WELCOME_PREFIX, user_id=user_id)
    return {"status": "cleared"}


@admin_router.post(
    "/api/v1/admin/sessions/reset",
    dependencies=[Depends(require_api_token)],
    tags=["admin"],
)
def reset_external_sessions(db: Session = Depends(get_db)) -> dict[str, int | str]:
    """Reset external WhatsApp chat sessions so the next message starts fresh with the Welcome Intro."""
    res = db.execute(delete(SessionModel).where(SessionModel.channel == "whatsapp_android"))
    db.commit()
    SessionRepository(db).record_audit(
        event_type="admin_sessions_reset",
        status="success",
        actor="admin",
        detail_json={"deleted_sessions": int(res.rowcount or 0)},
    )
    return {"status": "reset", "deleted_sessions": int(res.rowcount or 0)}


@admin_router.post(
    "/api/v1/admin/situation",
    response_model=AdminKnowledgeAck,
    dependencies=[Depends(require_api_token)],
    tags=["admin"],
)
def set_current_situation(
    payload: SituationIn,
    user_id: str = "owner",
    db: Session = Depends(get_db),
) -> AdminKnowledgeAck:
    """Set or replace the owner's active situation for Garvit replies."""
    text = payload.situation.strip()
    if contains_sensitive_secret(text):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Situation text cannot contain OTPs, passwords, or API secrets.",
        )
    intel_repo = IntelligenceRepository(db)
    _deactivate_prefixed(intel_repo, _SITUATION_PREFIX, user_id=user_id)
    expires_at = (
        datetime.now(timezone.utc) + timedelta(hours=payload.expires_in_hours)
        if payload.expires_in_hours
        else None
    )
    mem, _ = intel_repo.upsert_memory(
        user_id=user_id,
        category=MemoryCategory.USER_PREFERENCE.value,
        content=f"{_SITUATION_PREFIX} {text}",
        source_type=MemorySourceType.USER_STATED.value,
        confidence=1.0,
        expires_at=expires_at,
    )
    SessionRepository(db).record_audit(
        event_type="admin_situation_updated",
        status="success",
        actor="admin",
        detail_json={"memory_id": mem.id, "has_expiry": expires_at is not None},
    )
    return AdminKnowledgeAck(status="updated", chunks_saved=1, memory_ids=[mem.id])


@admin_router.delete(
    "/api/v1/admin/situation",
    dependencies=[Depends(require_api_token)],
    tags=["admin"],
)
def clear_current_situation(
    user_id: str = "owner",
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Clear the active situation."""
    intel_repo = IntelligenceRepository(db)
    _deactivate_prefixed(intel_repo, _SITUATION_PREFIX, user_id=user_id)
    SessionRepository(db).record_audit(
        event_type="admin_situation_cleared",
        status="success",
        actor="admin",
    )
    return {"status": "cleared"}


@admin_router.post(
    "/api/v1/admin/knowledge/text",
    response_model=AdminKnowledgeAck,
    dependencies=[Depends(require_api_token)],
    tags=["admin"],
)
def upload_text_knowledge(
    payload: TextKnowledgeIn,
    user_id: str = "owner",
    db: Session = Depends(get_db),
) -> AdminKnowledgeAck:
    """Ingest plain-text notes/FAQ into Lakebase long-term memory chunks."""
    if contains_sensitive_secret(payload.text):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Knowledge text cannot contain OTPs, passwords, or API secrets.",
        )
    chunks = _chunk_text(payload.text)
    if not chunks:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Text content is empty.")

    intel_repo = IntelligenceRepository(db)
    ids: list[str] = []
    title = payload.title.strip()
    for chunk in chunks[:30]:
        mem, _ = intel_repo.upsert_memory(
            user_id=user_id,
            category=MemoryCategory.IMPORTANT_CONTEXT.value,
            content=f"[Doc: {title}] {chunk}",
            source_type=MemorySourceType.USER_STATED.value,
            confidence=1.0,
        )
        ids.append(mem.id)

    SessionRepository(db).record_audit(
        event_type="admin_knowledge_text_uploaded",
        status="success",
        actor="admin",
        detail_json={"title": title, "chunks_saved": len(ids)},
    )
    return AdminKnowledgeAck(status="saved", chunks_saved=len(ids), memory_ids=ids)


@admin_router.post(
    "/api/v1/admin/knowledge/pdf",
    response_model=AdminKnowledgeAck,
    dependencies=[Depends(require_api_token)],
    tags=["admin"],
)
async def upload_pdf_knowledge(
    file: UploadFile = File(...),
    title: str = Form(default=""),
    user_id: str = "owner",
    db: Session = Depends(get_db),
) -> AdminKnowledgeAck:
    """Extract text from an uploaded PDF and store bounded chunks in Lakebase memory."""
    full_text, filename, page_count = await _read_validated_pdf_text(file)

    doc_title = title.strip() or filename
    chunks = _chunk_text(full_text)
    intel_repo = IntelligenceRepository(db)
    ids: list[str] = []
    for chunk in chunks[:40]:
        mem, _ = intel_repo.upsert_memory(
            user_id=user_id,
            category=MemoryCategory.IMPORTANT_CONTEXT.value,
            content=f"[PDF: {doc_title}] {chunk}",
            source_type=MemorySourceType.USER_STATED.value,
            confidence=1.0,
        )
        ids.append(mem.id)

    SessionRepository(db).record_audit(
        event_type="admin_knowledge_pdf_uploaded",
        status="success",
        actor="admin",
        detail_json={"title": doc_title, "pages": page_count, "chunks_saved": len(ids)},
    )
    return AdminKnowledgeAck(status="saved", chunks_saved=len(ids), memory_ids=ids)
