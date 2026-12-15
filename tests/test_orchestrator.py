"""Tests for AgentOrchestrator tool loop, audit logging, and optional live LLM check."""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.agent.orchestrator import AgentOrchestrator
from app.config import Settings
from app.db.models import AuditLogModel
from app.db.repository import SessionRepository
from app.db.session import create_db_engine, create_session_factory
from app.llm.base import LLMProviderError, LLMResult, LLMToolCall
from app.llm.openai_compat import build_llm_provider
from app.logging_config import JsonFormatter
from app.main import create_app
from app.schemas.agent import NormalizedInput
from app.tools.datetime_tool import build_default_tool_registry
from tests.conftest import RecordingStubLLMProvider, TEST_API_TOKEN


def test_orchestrator_executes_tool_and_records_audit_logs(db_url: str) -> None:
    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    db = session_factory()
    try:
        repo = SessionRepository(db)
        stub_llm = RecordingStubLLMProvider(
            [
                LLMResult(
                    content=None,
                    tool_calls=[
                        LLMToolCall(
                            id="call_1",
                            name="get_current_datetime",
                            arguments_json='{"timezone_name": "UTC"}',
                        )
                    ],
                    model="test-model",
                    provider="test_double",
                ),
                LLMResult(
                    content="The current UTC time has been checked.",
                    model="test-model",
                    provider="test_double",
                ),
            ]
        )
        orchestrator = AgentOrchestrator(
            repository=repo,
            llm_provider=stub_llm,
            tool_registry=build_default_tool_registry(),
        )
        response = orchestrator.handle_turn(
            NormalizedInput(channel="internal", message="What time is it in UTC?")
        )

        assert response.reply == "The current UTC time has been checked."
        assert len(response.tool_calls) == 1
        assert response.tool_calls[0].tool_name == "get_current_datetime"
        assert response.tool_calls[0].success is True

        # Verify audit logs recorded both tool execution and agent turn
        logs = list(db.scalars(select(AuditLogModel)).all())
        event_types = {log.event_type for log in logs}
        assert "tool_execution" in event_types
        assert "agent_turn" in event_types
    finally:
        db.close()
        engine.dispose()


def test_missing_llm_key_raises_clean_502_without_leaking_secrets(db_url: str) -> None:
    settings = Settings(
        app_env="test",
        agent_api_token=TEST_API_TOKEN,
        database_url=db_url,
        llm_provider="openai_compatible",
        llm_api_key="",
        sarvam_api_key="",
    )
    app = create_app(settings_override=settings)
    with TestClient(app) as tc:
        resp = tc.post(
            "/api/v1/agent/turn",
            headers={"Authorization": f"Bearer {TEST_API_TOKEN}"},
            json={"message": "Hello"},
        )
        assert resp.status_code == 502
        assert "LLM_API_KEY is not configured" in resp.json()["detail"]


def test_duplicate_identical_tool_calls_are_deduplicated(db_url: str) -> None:
    engine = create_db_engine(db_url)
    db = create_session_factory(engine)()
    try:
        stub_llm = RecordingStubLLMProvider(
            [
                LLMResult(
                    content=None,
                    tool_calls=[
                        LLMToolCall(
                            id="call_1",
                            name="get_current_datetime",
                            arguments_json='{"timezone_name": "UTC"}',
                        )
                    ],
                ),
                LLMResult(
                    content=None,
                    tool_calls=[
                        LLMToolCall(
                            id="call_2",
                            name="get_current_datetime",
                            arguments_json='{"timezone_name": "UTC"}',
                        )
                    ],
                ),
                LLMResult(content="Done."),
            ]
        )
        orchestrator = AgentOrchestrator(
            repository=SessionRepository(db),
            llm_provider=stub_llm,
            tool_registry=build_default_tool_registry(),
        )
        resp = orchestrator.handle_turn(NormalizedInput(message="Time?"))
        assert resp.reply == "Done."
        assert len(resp.tool_calls) == 1
    finally:
        db.close()
        engine.dispose()


def test_json_formatter_redacts_secrets() -> None:
    import logging

    formatter = JsonFormatter()
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Auth header Bearer super-secret-token-123",
        args=(),
        exc_info=None,
    )
    record.extra_fields = {"api_key": "sk-secret", "safe": "ok"}
    formatted = formatter.format(record)
    assert "super-secret-token-123" not in formatted
    assert "sk-secret" not in formatted
    assert "[REDACTED]" in formatted


def _has_live_llm_credentials() -> bool:
    s = Settings()
    if s.llm_provider.strip().lower() == "sarvam":
        return bool(s.sarvam_api_key.get_secret_value().strip() or s.llm_api_key.get_secret_value().strip())
    return bool(s.llm_api_key.get_secret_value().strip())


@pytest.mark.skipif(
    not _has_live_llm_credentials(),
    reason="Live LLM integration test requires SARVAM_API_KEY or LLM_API_KEY in .env/environment.",
)
def test_live_llm_provider_integration(db_url: str) -> None:
    """Runs against the configured real LLM provider (Sarvam AI or OpenAI-compatible)."""
    from app.intelligence.classifier import IntentClassifier

    settings = Settings(database_url=db_url, agent_api_token=TEST_API_TOKEN)
    provider = build_llm_provider(settings)
    engine = create_db_engine(db_url)
    db = create_session_factory(engine)()
    try:
        orchestrator = AgentOrchestrator(
            repository=SessionRepository(db),
            llm_provider=provider,
            tool_registry=build_default_tool_registry(),
            classifier=IntentClassifier(provider, default_timezone=settings.default_timezone),
        )
        response = orchestrator.handle_turn(
            NormalizedInput(
                channel="live_test",
                message="Abhi India mein kya time ho raha hai? Use your datetime tool to check.",
            )
        )
        assert response.reply
        assert response.provider == settings.llm_provider
        assert response.classification is not None
    finally:
        db.close()
        engine.dispose()
