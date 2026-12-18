"""FastAPI application entry point and centralized exception handling."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.agent.orchestrator import SessionAccessError, SessionNotFoundError
from app.api.admin_routes import admin_router
from app.api.bridge_routes import BridgeProcessingError, bridge_router
from app.api.productivity_routes import productivity_router
from app.api.routes import router
from app.config import Settings, get_settings
from app.db.session import create_db_engine, create_session_factory
from app.llm.base import LLMProviderError
from app.logging_config import configure_logging, get_logger
from app.tools.datetime_tool import build_default_tool_registry
from app.voice.audio_storage import AudioValidationError
from app.voice.stt_base import STTProviderError
from app.voice.tts_base import TTSProviderError

logger = get_logger(__name__)


def _validate_startup_config(settings: Settings) -> None:
    """Log non-secret warnings/errors for missing critical runtime configuration."""
    missing: list[str] = []
    if not settings.agent_api_token.get_secret_value().strip():
        missing.append("AGENT_API_TOKEN")
    if settings.llm_provider.strip().lower() == "sarvam" and not (
        settings.sarvam_api_key.get_secret_value().strip()
        or settings.llm_api_key.get_secret_value().strip()
    ):
        missing.append("SARVAM_API_KEY")
    elif settings.llm_provider.strip().lower() == "openai_compatible" and not settings.llm_api_key.get_secret_value().strip():
        missing.append("LLM_API_KEY")
    if not settings.database_url.strip():
        missing.append("DATABASE_URL")

    if missing and settings.app_env.lower() != "test":
        logger.error(
            "Missing critical startup configuration",
            extra={"extra_fields": {"missing_keys": missing, "env": settings.app_env}},
        )
    if settings.app_env.lower() == "production" and not settings.enable_bridge_auto_reply:
        logger.warning(
            "Bridge auto-reply is disabled in production configuration",
            extra={"extra_fields": {"enable_bridge_auto_reply": False}},
        )


def create_app(settings_override: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = settings_override or get_settings()
    configure_logging(settings.log_level)
    _validate_startup_config(settings)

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

    @app.exception_handler(AudioValidationError)
    async def audio_validation_handler(_request: Request, exc: AudioValidationError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})

    @app.exception_handler(STTProviderError)
    async def stt_error_handler(_request: Request, exc: STTProviderError) -> JSONResponse:
        code = status.HTTP_504_GATEWAY_TIMEOUT if exc.is_timeout else status.HTTP_502_BAD_GATEWAY
        return JSONResponse(status_code=code, content={"detail": str(exc)})

    @app.exception_handler(TTSProviderError)
    async def tts_error_handler(_request: Request, exc: TTSProviderError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_502_BAD_GATEWAY, content={"detail": str(exc)})

    @app.exception_handler(BridgeProcessingError)
    async def bridge_processing_error_handler(
        _request: Request, exc: BridgeProcessingError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "status": "failed",
                "trace_id": exc.trace_id,
                "processing_stage": exc.processing_stage,
                "reply_decision": {
                    "status": "failed",
                    "reason_code": exc.reason_code.value,
                    "detail": exc.detail,
                },
                "detail": exc.detail,
            },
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
    app.include_router(productivity_router)
    app.include_router(admin_router)
    return app


app = create_app()
