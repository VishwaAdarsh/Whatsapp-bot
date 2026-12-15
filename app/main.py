"""FastAPI application entry point and centralized exception handling."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.agent.orchestrator import SessionAccessError, SessionNotFoundError
from app.api.bridge_routes import bridge_router
from app.api.routes import router
from app.config import Settings, get_settings
from app.db.session import create_db_engine, create_session_factory
from app.llm.base import LLMProviderError
from app.logging_config import configure_logging, get_logger
from app.tools.datetime_tool import build_default_tool_registry

logger = get_logger(__name__)


def create_app(settings_override: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = settings_override or get_settings()
    configure_logging(settings.log_level)

    engine = create_db_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    tool_registry = build_default_tool_registry()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("Application starting", extra={"extra_fields": {"env": settings.app_env}})
        yield
        engine.dispose()
        logger.info("Application stopped")

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.tool_registry = tool_registry

    @app.exception_handler(SessionNotFoundError)
    async def session_not_found_handler(_request: Request, exc: SessionNotFoundError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc)},
        )

    @app.exception_handler(SessionAccessError)
    async def session_access_handler(_request: Request, exc: SessionAccessError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": str(exc)},
        )

    @app.exception_handler(LLMProviderError)
    async def llm_error_handler(_request: Request, exc: LLMProviderError) -> JSONResponse:
        logger.error("LLM provider error", extra={"extra_fields": {"detail": str(exc)}})
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"detail": str(exc)},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"detail": "Invalid request payload.", "errors": exc.errors()},
        )

    @app.exception_handler(Exception)
    async def unhandled_error_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled application error", extra={"extra_fields": {"error_type": exc.__class__.__name__}})
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error."},
        )

    app.include_router(router)
    app.include_router(bridge_router)
    return app


app = create_app()
