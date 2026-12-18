"""Tests for /health, Bearer token authentication, and request validation."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.conftest import TEST_API_TOKEN


def test_health_endpoint(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["database_connected"] is True
    head_resp = client.head("/health")
    assert head_resp.status_code == 200


def test_protected_endpoints_reject_missing_and_invalid_token(client: TestClient) -> None:
    # Missing auth
    resp_missing = client.get("/api/v1/sessions")
    assert resp_missing.status_code == 401

    # Wrong token
    resp_wrong = client.post(
        "/api/v1/agent/turn",
        headers={"Authorization": "Bearer wrong-token"},
        json={"message": "Hello"},
    )
    assert resp_wrong.status_code == 403


def test_unconfigured_server_token_fails_closed(db_url: str) -> None:
    settings = Settings(app_env="test", agent_api_token="", database_url=db_url)
    app = create_app(settings_override=settings)
    with TestClient(app) as tc:
        resp = tc.get("/api/v1/sessions", headers={"Authorization": "Bearer anything"})
        assert resp.status_code == 503


def test_invalid_agent_turn_payload_rejected(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/agent/turn",
        headers={"Authorization": f"Bearer {TEST_API_TOKEN}"},
        json={"message": ""},
    )
    assert resp.status_code == 422
