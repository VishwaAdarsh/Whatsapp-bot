"""HTTP route definitions for health, sessions, and agent turns."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.agent.orchestrator import AgentOrchestrator
from app.api.deps import get_db, get_orchestrator, require_api_token
from app.db.repository import SessionRepository
from app.db.session import check_database_connection
from app.schemas.agent import (
    AgentResponse,
    MessageOut,
    NormalizedInput,
    SessionDetailOut,
    SessionOut,
)

router = APIRouter()


@router.get("/health", tags=["system"])
def health_check(request: Request) -> dict[str, object]:
    """Liveness and database connectivity check."""
    db_ok = check_database_connection(request.app.state.engine)
    return {
        "status": "ok" if db_ok else "degraded",
        "database_connected": db_ok,
    }


@router.post(
    "/api/v1/agent/turn",
    response_model=AgentResponse,
    dependencies=[Depends(require_api_token)],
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
