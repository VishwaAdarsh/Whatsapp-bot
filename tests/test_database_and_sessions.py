"""Tests for database migrations, session persistence across restarts, and message history."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import inspect

from app.api.deps import get_llm_provider
from app.config import Settings
from app.db.session import create_db_engine, normalize_database_url
from app.llm.base import LLMResult
from app.main import create_app
from tests.conftest import RecordingStubLLMProvider, TEST_API_TOKEN


def test_alembic_creates_expected_tables(db_url: str) -> None:
    engine = create_db_engine(db_url)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    engine.dispose()
    assert {"sessions", "messages", "audit_logs", "alembic_version"}.issubset(tables)


def test_session_and_messages_persist_across_app_restart(db_url: str) -> None:
    headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}

    # First app instance creates a session and stores messages
    settings_1 = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    app_1 = create_app(settings_override=settings_1)
    app_1.dependency_overrides[get_llm_provider] = lambda: RecordingStubLLMProvider(
        [
            LLMResult(
                content='{"intent":"GENERAL_QUESTION","confidence":0.95}',
                model="test-model",
                provider="test_double",
            ),
            LLMResult(content="First reply", model="test-model", provider="test_double"),
        ]
    )
    with TestClient(app_1) as client_1:
        r1 = client_1.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={"channel": "cli_test", "external_user_id": "owner", "message": "Hi agent"},
        )
        assert r1.status_code == 200
        session_id = r1.json()["session_id"]

    # Second app instance (simulating process restart) retrieves the persisted session
    settings_2 = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    app_2 = create_app(settings_override=settings_2)
    with TestClient(app_2) as client_2:
        detail = client_2.get(f"/api/v1/sessions/{session_id}", headers=headers)
        assert detail.status_code == 200
        data = detail.json()
        assert data["id"] == session_id
        assert data["channel"] == "cli_test"
        assert [m["role"] for m in data["messages"]] == ["user", "assistant"]
        assert [m["content"] for m in data["messages"]] == ["Hi agent", "First reply"]


def test_unknown_session_returns_404(client: TestClient) -> None:
    resp = client.get(
        "/api/v1/sessions/non-existent-id",
        headers={"Authorization": f"Bearer {TEST_API_TOKEN}"},
    )
    assert resp.status_code == 404


def test_session_isolation_rejects_cross_user_and_missing_session_on_turn(db_url: str) -> None:
    headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}
    settings = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_llm_provider] = lambda: RecordingStubLLMProvider(
        [LLMResult(content="ok", model="test-model", provider="test_double")]
    )
    with TestClient(app) as tc:
        r1 = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={"channel": "whatsapp", "external_user_id": "owner_1", "message": "Hello"},
        )
        assert r1.status_code == 200
        sid = r1.json()["session_id"]

        # Cross-user access attempt
        r_cross = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={
                "session_id": sid,
                "channel": "whatsapp",
                "external_user_id": "other_user",
                "message": "Read context",
            },
        )
        assert r_cross.status_code == 403

        # Non-existent session_id on turn
        r_missing = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={"session_id": "does-not-exist", "channel": "whatsapp", "message": "Hello"},
        )
        assert r_missing.status_code == 404


def test_normalize_database_url_for_postgres_and_lakebase() -> None:
    assert (
        normalize_database_url("postgres://u:p@host:5432/db?sslmode=require")
        == "postgresql+psycopg://u:p@host:5432/db?sslmode=require"
    )
    assert (
        normalize_database_url("postgresql://u:p@host:5432/db")
        == "postgresql+psycopg://u:p@host:5432/db"
    )
    assert normalize_database_url("sqlite:///./agent_dev.db") == "sqlite:///./agent_dev.db"
