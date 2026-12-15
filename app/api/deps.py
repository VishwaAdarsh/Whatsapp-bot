"""FastAPI dependencies for authentication, database sessions, and orchestrator wiring."""

from __future__ import annotations

import hmac
import time
from collections.abc import Generator

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.agent.orchestrator import AgentOrchestrator
from app.config import Settings
from app.db.bridge_repository import BridgeRepository, hash_secret
from app.db.models import DeviceModel
from app.db.repository import SessionRepository
from app.llm.base import LLMProvider
from app.llm.openai_compat import build_llm_provider
from app.tools.base import ToolRegistry
from app.tools.datetime_tool import build_default_tool_registry

_bearer_scheme = HTTPBearer(auto_error=False)


def get_db(request: Request) -> Generator[Session, None, None]:
    """Yield a SQLAlchemy Session from app state."""
    session_factory = request.app.state.session_factory
    db = session_factory()
    try:
        yield db
    finally:
        db.close()


def get_app_settings(request: Request) -> Settings:
    """Return the Settings instance bound to the FastAPI application."""
    return request.app.state.settings


def require_api_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: Settings = Depends(get_app_settings),
) -> None:
    """Enforce Bearer token authentication on protected endpoints."""
    expected = settings.agent_api_token.get_secret_value().strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server authentication token is not configured.",
        )
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Bearer authentication credentials.",
        )
    if not hmac.compare_digest(credentials.credentials, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid authentication token.",
        )


def get_llm_provider(settings: Settings = Depends(get_app_settings)) -> LLMProvider:
    """Build the configured LLM provider."""
    return build_llm_provider(settings)


def get_tool_registry(request: Request) -> ToolRegistry:
    """Return the application's ToolRegistry."""
    registry = getattr(request.app.state, "tool_registry", None)
    if registry is None:
        registry = build_default_tool_registry()
        request.app.state.tool_registry = registry
    return registry


def get_orchestrator(
    db: Session = Depends(get_db),
    llm_provider: LLMProvider = Depends(get_llm_provider),
    tool_registry: ToolRegistry = Depends(get_tool_registry),
    settings: Settings = Depends(get_app_settings),
) -> AgentOrchestrator:
    """Construct an AgentOrchestrator wired with repository, LLM, and tools."""
    return AgentOrchestrator(
        repository=SessionRepository(db),
        llm_provider=llm_provider,
        tool_registry=tool_registry,
        max_context_messages=settings.max_context_messages,
        max_tool_iterations=settings.max_tool_iterations,
    )



def require_device_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    x_timestamp: str | None = Header(default=None, alias="X-Timestamp"),
    db: Session = Depends(get_db),
) -> DeviceModel:
    """Authenticate an enrolled Android bridge device via Device ID + hashed token + replay window."""
    if not x_device_id or credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing device authentication headers.",
        )

    if x_timestamp is not None:
        try:
            ts = int(x_timestamp)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid X-Timestamp header.",
            ) from exc
        if abs(int(time.time()) - ts) > 300:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Request timestamp outside allowed replay window.",
            )

    repo = BridgeRepository(db)
    device = repo.get_device(x_device_id)
    if device is None or not device.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Device is not enrolled or has been revoked.",
        )

    presented_hash = hash_secret(credentials.credentials)
    if not hmac.compare_digest(presented_hash, device.token_hash):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid device token.",
        )

    repo.touch_device(device)
    return device
