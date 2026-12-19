"""HTTP route definitions for health, sessions, and agent turns."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.agent.orchestrator import AgentOrchestrator
from app.api.deps import enforce_agent_rate_limit, get_app_settings, get_db, get_orchestrator, require_api_token
from app.config import Settings
from app.db.bridge_repository import BridgeRepository
from app.db.intelligence_repository import IntelligenceRepository
from app.db.repository import SessionRepository
from app.db.session import check_database_connection
from app.intelligence.memory_service import contains_sensitive_secret
from app.observability import metrics
from app.schemas.agent import (
    AgentResponse,
    MessageOut,
    NormalizedInput,
    SessionDetailOut,
    SessionOut,
)
from app.schemas.intelligence import (
    ContactCreateIn,
    ContactOut,
    MemoryCategory,
    MemoryCreateIn,
    MemoryOut,
    MemorySourceType,
    MemoryUpdateIn,
)

router = APIRouter()


@router.api_route("/health", methods=["GET", "HEAD"], tags=["system"])
def health_check(request: Request) -> JSONResponse:
    """Dependency-aware health check (returns 503 when PostgreSQL/DB is unreachable)."""
    db_ok = check_database_connection(request.app.state.engine)
    return JSONResponse(
        status_code=status.HTTP_200_OK if db_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "status": "ok" if db_ok else "degraded",
            "database_connected": db_ok,
        },
    )


@router.api_route("/health/live", methods=["GET", "HEAD"], tags=["system"])
def liveness_check() -> dict[str, str]:
    """Process liveness probe."""
    return {"status": "alive"}


@router.api_route("/health/ready", methods=["GET", "HEAD"], tags=["system"])
def readiness_check(request: Request, settings: Settings = Depends(get_app_settings)) -> JSONResponse:
    """Readiness probe checking database connectivity and critical server configuration."""
    db_ok = check_database_connection(request.app.state.engine)
    token_ok = bool(settings.agent_api_token.get_secret_value().strip())
    llm_ok = bool(
        settings.sarvam_api_key.get_secret_value().strip()
        or settings.llm_api_key.get_secret_value().strip()
    )
    ready = db_ok and token_ok and llm_ok
    return JSONResponse(
        status_code=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "status": "ready" if ready else "not_ready",
            "database_connected": db_ok,
            "auth_configured": token_ok,
            "llm_configured": llm_ok,
        },
    )


@router.get("/api/v1/metrics", dependencies=[Depends(require_api_token)], tags=["system"])
def get_metrics(db: Session = Depends(get_db)) -> dict[str, object]:
    """Return bounded operational counters, duration stats, and pending replies gauge."""
    pending_count = BridgeRepository(db).count_pending_replies()
    return metrics.snapshot(pending_replies_count=pending_count)


@router.get("/api/v1/diagnostics", dependencies=[Depends(require_api_token)], tags=["system"])
def get_system_diagnostics(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, object]:
    """Authenticated system diagnostics without exposing secrets or message contents."""
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import desc, select
    from app.db.models import AuditLogModel, ProcessedEventModel, ProductivityPreferenceModel

    db_ok = check_database_connection(request.app.state.engine)
    pref = db.get(ProductivityPreferenceModel, "owner")
    recent_events = list(
        db.scalars(select(ProcessedEventModel).order_by(desc(ProcessedEventModel.created_at)).limit(15)).all()
    )
    last_hb = db.scalars(
        select(AuditLogModel)
        .where(AuditLogModel.event_type == "worker_heartbeat")
        .order_by(desc(AuditLogModel.created_at))
        .limit(1)
    ).first()
    worker_alive = False
    if last_hb is not None and last_hb.created_at is not None:
        hb_utc = (
            last_hb.created_at.replace(tzinfo=timezone.utc)
            if last_hb.created_at.tzinfo is None
            else last_hb.created_at.astimezone(timezone.utc)
        )
        worker_alive = (datetime.now(timezone.utc) - hb_utc) <= timedelta(seconds=180)
    pending_count = BridgeRepository(db).count_pending_replies()

    def _to_utc(dt: datetime) -> datetime:
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)

    def _event_entry(e: ProcessedEventModel) -> dict[str, object]:
        lag_seconds: float | None = None
        if e.event_timestamp_utc is not None and e.created_at is not None:
            lag_seconds = round(max(0.0, (_to_utc(e.created_at) - _to_utc(e.event_timestamp_utc)).total_seconds()), 2)
        return {
            "trace_id": e.trace_id,
            "status": e.status,
            "stage": e.processing_stage,
            "decision_status": e.decision_status,
            "reason_code": e.decision_reason_code,
            "event_timestamp_utc": e.event_timestamp_utc.isoformat() if e.event_timestamp_utc else None,
            "created_at": e.created_at.isoformat() if e.created_at else None,
            "delivery_lag_seconds": lag_seconds,
        }

    return {
        "database_connected": db_ok,
        "enable_bridge_auto_reply": settings.enable_bridge_auto_reply,
        "agent_paused": pref.agent_paused if pref else False,
        "llm_provider": settings.llm_provider,
        "llm_model": settings.llm_model,
        "worker_status": "running" if worker_alive else "not_detected_or_stale",
        "last_worker_heartbeat_utc": last_hb.created_at.isoformat() if last_hb and last_hb.created_at else None,
        "pending_replies_count": pending_count,
        "recent_event_decisions": [_event_entry(e) for e in recent_events],
        "metrics": metrics.snapshot(pending_replies_count=pending_count),
    }


@router.post(
    "/api/v1/agent/turn",
    response_model=AgentResponse,
    dependencies=[Depends(require_api_token), Depends(enforce_agent_rate_limit)],
    tags=["agent"],
)
def run_agent_turn(
    payload: NormalizedInput,
    orchestrator: AgentOrchestrator = Depends(get_orchestrator),
) -> AgentResponse:
    """Process one channel-agnostic user turn through the AgentOrchestrator."""
    return orchestrator.handle_turn(payload)


@router.get(
    "/api/v1/sessions",
    response_model=list[SessionOut],
    dependencies=[Depends(require_api_token)],
    tags=["sessions"],
)
def list_sessions(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> list[SessionOut]:
    """List recent persistent conversation sessions."""
    repo = SessionRepository(db)
    sessions = repo.list_sessions(limit=limit)
    return [
        SessionOut(
            id=s.id,
            channel=s.channel,
            external_user_id=s.external_user_id,
            title=s.title,
            created_at=s.created_at,
            updated_at=s.updated_at,
        )
        for s in sessions
    ]


@router.get(
    "/api/v1/sessions/{session_id}",
    response_model=SessionDetailOut,
    dependencies=[Depends(require_api_token)],
    tags=["sessions"],
)
def get_session_detail(
    session_id: str,
    message_limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> SessionDetailOut:
    """Retrieve a persistent session and its recent message history."""
    repo = SessionRepository(db)
    session = repo.get_session(session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found.",
        )
    messages = repo.get_recent_messages(session_id=session.id, limit=message_limit)
    return SessionDetailOut(
        id=session.id,
        channel=session.channel,
        external_user_id=session.external_user_id,
        title=session.title,
        created_at=session.created_at,
        updated_at=session.updated_at,
        messages=[
            MessageOut(
                id=m.id,
                session_id=m.session_id,
                role=m.role,
                content=m.content,
                created_at=m.created_at,
            )
            for m in messages
        ],
    )



@router.post(
    "/api/v1/contacts",
    response_model=ContactOut,
    dependencies=[Depends(require_api_token)],
    tags=["contacts"],
)
def create_contact(
    payload: ContactCreateIn,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> ContactOut:
    """Create a manually authorized contact record."""
    contact = IntelligenceRepository(db).create_contact(
        display_name=payload.display_name,
        user_id=user_id,
        aliases=payload.aliases,
        phone_e164=payload.phone_e164,
        relationship_label=payload.relationship_label,
        notes=payload.notes,
        auto_reply_enabled=payload.auto_reply_enabled,
    )
    return ContactOut(
        id=contact.id,
        user_id=contact.user_id,
        display_name=contact.display_name,
        aliases=contact.aliases_json or [],
        phone_e164=contact.phone_e164,
        relationship_label=contact.relationship_label,
        notes=contact.notes,
        auto_reply_enabled=contact.auto_reply_enabled,
        created_at=contact.created_at,
    )


@router.get(
    "/api/v1/contacts",
    response_model=list[ContactOut],
    dependencies=[Depends(require_api_token)],
    tags=["contacts"],
)
def list_contacts(
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> list[ContactOut]:
    """List authorized contacts for a user."""
    rows = IntelligenceRepository(db).list_contacts(user_id=user_id)
    return [
        ContactOut(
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
        for c in rows
    ]


@router.patch(
    "/api/v1/contacts/{contact_id}/auto-reply",
    response_model=ContactOut,
    dependencies=[Depends(require_api_token)],
    tags=["contacts"],
)
def toggle_contact_auto_reply(
    contact_id: str,
    enabled: bool = Query(...),
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> ContactOut:
    """Select or unselect a contact for agentic WhatsApp auto-replies."""
    updated = IntelligenceRepository(db).set_contact_auto_reply(
        contact_id=contact_id, enabled=enabled, user_id=user_id
    )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found.")
    return ContactOut(
        id=updated.id,
        user_id=updated.user_id,
        display_name=updated.display_name,
        aliases=updated.aliases_json or [],
        phone_e164=updated.phone_e164,
        relationship_label=updated.relationship_label,
        notes=updated.notes,
        auto_reply_enabled=updated.auto_reply_enabled,
        created_at=updated.created_at,
    )


@router.post(
    "/api/v1/memories",
    response_model=MemoryOut,
    dependencies=[Depends(require_api_token)],
    tags=["memories"],
)
def create_memory(
    payload: MemoryCreateIn,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> MemoryOut:
    """Explicitly store or deduplicate a long-term memory."""
    if contains_sensitive_secret(payload.content):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sensitive credentials, OTPs, or financial numbers cannot be stored as memory.",
        )
    mem, _ = IntelligenceRepository(db).upsert_memory(
        user_id=user_id,
        category=payload.category.value,
        content=payload.content,
        source_type=payload.source_type.value,
        contact_id=payload.contact_id,
        confidence=payload.confidence,
        retention_policy=payload.retention_policy,
    )
    return MemoryOut(
        id=mem.id,
        user_id=mem.user_id,
        category=MemoryCategory(mem.category),
        content=mem.content,
        source_type=MemorySourceType(mem.source_type),
        confidence=mem.confidence,
        is_active=mem.is_active,
        contact_id=mem.contact_id,
        created_at=mem.created_at,
        updated_at=mem.updated_at,
        last_accessed_at=mem.last_accessed_at,
    )


@router.get(
    "/api/v1/memories",
    response_model=list[MemoryOut],
    dependencies=[Depends(require_api_token)],
    tags=["memories"],
)
def list_memories(
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[MemoryOut]:
    """List active long-term memories for a user."""
    rows = IntelligenceRepository(db).list_active_memories(user_id=user_id, limit=limit)
    return [
        MemoryOut(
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
        for m in rows
    ]


@router.delete(
    "/api/v1/memories/{memory_id}",
    dependencies=[Depends(require_api_token)],
    tags=["memories"],
)
def delete_memory(
    memory_id: str,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Soft-delete (deactivate) a stored memory for a user."""
    deleted = IntelligenceRepository(db).deactivate_memory(memory_id=memory_id, user_id=user_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory not found.")
    return {"memory_id": memory_id, "status": "deleted"}



@router.patch(
    "/api/v1/memories/{memory_id}",
    response_model=MemoryOut,
    dependencies=[Depends(require_api_token)],
    tags=["memories"],
)
def update_memory(
    memory_id: str,
    payload: MemoryUpdateIn,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> MemoryOut:
    """Explicitly correct/update a stored memory for a user."""
    if contains_sensitive_secret(payload.content):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sensitive credentials, OTPs, or financial numbers cannot be stored as memory.",
        )
    updated = IntelligenceRepository(db).update_memory_content(
        memory_id=memory_id,
        user_id=user_id,
        new_content=payload.content,
    )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory not found.")
    return MemoryOut(
        id=updated.id,
        user_id=updated.user_id,
        category=MemoryCategory(updated.category),
        content=updated.content,
        source_type=MemorySourceType(updated.source_type),
        confidence=updated.confidence,
        is_active=updated.is_active,
        contact_id=updated.contact_id,
        created_at=updated.created_at,
        updated_at=updated.updated_at,
        last_accessed_at=updated.last_accessed_at,
    )



@router.post(
    "/api/v1/agent/pause",
    dependencies=[Depends(require_api_token)],
    tags=["agent"],
)
def set_agent_pause(
    paused: bool = Query(...),
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Global emergency pause / kill switch for the agent and scheduler."""
    from app.db.models import ProductivityPreferenceModel

    pref = db.get(ProductivityPreferenceModel, user_id)
    if pref is None:
        pref = ProductivityPreferenceModel(user_id=user_id, agent_paused=paused)
        db.add(pref)
    else:
        pref.agent_paused = paused
    db.commit()
    SessionRepository(db).record_audit(
        event_type="agent_emergency_pause",
        status="paused" if paused else "resumed",
        actor="owner",
        detail_json={"user_id": user_id, "agent_paused": paused},
    )
    return {"user_id": user_id, "agent_paused": paused}


@router.get(
    "/api/v1/agent/status",
    dependencies=[Depends(require_api_token)],
    tags=["agent"],
)
def get_agent_status(
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Return current agent pause state and readiness."""
    from app.db.models import ProductivityPreferenceModel

    pref = db.get(ProductivityPreferenceModel, user_id)
    return {
        "user_id": user_id,
        "agent_paused": pref.agent_paused if pref else False,
    }
