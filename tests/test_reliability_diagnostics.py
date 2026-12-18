"""Comprehensive PRD Phase B-F tests: traceability, 19 reason codes, idempotency, AI/DB failures, and recovery."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.api.deps import get_llm_provider
from app.config import Settings
from app.db.bridge_repository import BridgeRepository
from app.db.models import AuditLogModel, ProcessedEventModel, ReplyInstructionModel
from app.db.session import create_db_engine, create_session_factory
from app.llm.base import LLMErrorCategory, LLMMessage, LLMProvider, LLMProviderError, LLMResult, ToolDefinition
from app.llm.sarvam_provider import SarvamAIProvider
from app.main import create_app
from app.observability import metrics
from app.schemas.bridge import ReplyReasonCode
from app.worker import record_worker_heartbeat_if_due
from tests.conftest import RecordingStubLLMProvider, TEST_API_TOKEN
from tests.test_bridge_pairing_and_events import _pair_test_device


class _FailingLLMProvider(LLMProvider):
    provider_name = "failing_stub"
    model_name = "stub-model"

    def __init__(self, exc: LLMProviderError) -> None:
        self._exc = exc

    def generate(
        self,
        messages: list[LLMMessage],
        tools: list[ToolDefinition] | None = None,
        json_mode: bool = False,
    ) -> LLMResult:
        raise self._exc


def _event_payload(device_id: str, event_id: str, **overrides) -> dict:
    base = {
        "event_id": event_id,
        "device_id": device_id,
        "source_application": "com.whatsapp",
        "conversation_identifier": "+919876543210",
        "sender_display_name": "+919876543210",
        "message_text": "Hello Kaju",
        "event_timestamp": datetime.now(timezone.utc).isoformat(),
        "event_type": "notification_posted",
        "is_group": False,
        "is_redacted": False,
        "available_reply_actions": [
            {"action_key": "action_0", "title": "Reply", "supports_free_form": True, "has_pending_intent": True}
        ],
    }
    base.update(overrides)
    return base


def test_every_reply_decision_gate_returns_exact_reason_code_and_trace_id(db_url: str) -> None:
    metrics.reset()
    admin_headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}

    # 1. Global AUTO_REPLY_DISABLED
    app_off = create_app(
        settings_override=Settings(
            app_env="test",
            agent_api_token=TEST_API_TOKEN,
            database_url=db_url,
            enable_bridge_auto_reply=False,
        )
    )
    app_off.dependency_overrides[get_llm_provider] = lambda: RecordingStubLLMProvider([LLMResult(content="Noted.")])
    with TestClient(app_off) as tc:
        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}
        r_off = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-auto-off", trace_id="tr-custom-off"),
        )
        assert r_off.status_code == 200
        body = r_off.json()
        assert body["trace_id"] == "tr-custom-off"
        assert body["reply_decision"]["status"] == "skipped"
        assert body["reply_decision"]["reason_code"] == ReplyReasonCode.AUTO_REPLY_DISABLED.value
        assert body["pending_reply_id"] is None

    # 2. Remaining policy gates with enable_bridge_auto_reply=True
    app = create_app(
        settings_override=Settings(
            app_env="test",
            agent_api_token=TEST_API_TOKEN,
            database_url=db_url,
            enable_bridge_auto_reply=True,
        )
    )
    stub = RecordingStubLLMProvider(
        [
            LLMResult(content="Missing conv reply"),
            LLMResult(content="No action reply"),
            LLMResult(content=""),  # Empty AI response
            LLMResult(content="Saved contact ignored"),
            LLMResult(content="Group ignored"),
            LLMResult(content="Cannot share OTP"),
            LLMResult(content="First quick reply"),
            LLMResult(content="Second quick reply in 5s"),
            LLMResult(content="Echo check reply"),
            LLMResult(content="Group reply allowed!"),
            LLMResult(content="Unknown sender allowed!"),
        ]
    )
    app.dependency_overrides[get_llm_provider] = lambda: stub

    with TestClient(app) as tc:
        # Missing conversation ID
        r_missing = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id, "evt-no-conv", conversation_identifier=None, sender_display_name=None
            ),
        )
        assert r_missing.json()["reply_decision"]["reason_code"] == ReplyReasonCode.MISSING_CONVERSATION_ID.value

        # Missing usable reply action (has_pending_intent=False / supports_free_form=False)
        r_no_act = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id,
                "evt-no-act",
                available_reply_actions=[
                    {"action_key": "action_0", "title": "Reply", "supports_free_form": True, "has_pending_intent": False}
                ],
            ),
        )
        assert r_no_act.json()["reply_decision"]["reason_code"] == ReplyReasonCode.NO_REPLY_ACTION.value

        # Empty AI response -> must NOT queue fabricated reply
        r_empty = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-empty-ai"),
        )
        assert r_empty.json()["reply_decision"]["reason_code"] == ReplyReasonCode.EMPTY_AI_REPLY.value
        assert r_empty.json()["pending_reply_id"] is None

        # Saved contact with auto_reply_enabled=False
        tc.post(
            "/api/v1/contacts",
            headers=admin_headers,
            json={"display_name": "Karan", "auto_reply_enabled": False},
        )
        r_contact_off = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id, "evt-karan-off", conversation_identifier="Karan", sender_display_name="Karan"
            ),
        )
        assert r_contact_off.json()["reply_decision"]["reason_code"] == ReplyReasonCode.CONTACT_AUTO_REPLY_DISABLED.value

        # Group with auto-reply disabled
        r_grp_off = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id,
                "evt-grp-off",
                conversation_identifier="College Group",
                sender_display_name="Someone",
                is_group=True,
            ),
        )
        assert r_grp_off.json()["reply_decision"]["reason_code"] == ReplyReasonCode.GROUP_AUTO_REPLY_DISABLED.value

        # Sensitive policy rejection
        r_otp = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-otp", message_text="Please send OTP 123456 now"),
        )
        assert r_otp.json()["reply_decision"]["reason_code"] == ReplyReasonCode.SENSITIVE_POLICY_BLOCKED.value

        # Recent 5s burst suppression & 60s echo suppression on +919876543210
        r_ok1 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-burst-1", message_text="Hi"),
        )
        assert r_ok1.json()["reply_decision"]["reason_code"] == ReplyReasonCode.REPLY_QUEUED.value
        r_burst = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-burst-2", message_text="Followup fast"),
        )
        assert r_burst.json()["reply_decision"]["reason_code"] == ReplyReasonCode.RECENT_REPLY_DUPLICATE.value

        # Echo suppression (notification matching last sent reply text) - test on distinct thread after aging 5s window
        r_echo_seed = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id,
                "evt-echo-1",
                conversation_identifier="+919000000001",
                sender_display_name="+919000000001",
                message_text="Hello there",
            ),
        )
        assert r_echo_seed.json()["reply_decision"]["reason_code"] == ReplyReasonCode.REPLY_QUEUED.value
        # Age the reply past 5s but still within 60s in DB
        engine = create_db_engine(db_url)
        sf = create_session_factory(engine)
        with sf() as db:
            row = db.get(ReplyInstructionModel, r_echo_seed.json()["pending_reply_id"])
            row.created_at = datetime.now(timezone.utc) - timedelta(seconds=15)
            db.commit()
        engine.dispose()

        r_echo = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id,
                "evt-echo-2",
                conversation_identifier="+919000000001",
                sender_display_name="+919000000001",
                message_text=r_echo_seed.json()["pending_reply_text"],
            ),
        )
        assert r_echo.json()["reply_decision"]["reason_code"] == ReplyReasonCode.REPLY_ECHO_SUPPRESSED.value

        # Group with auto-reply enabled -> queued
        tc.post(
            "/api/v1/contacts",
            headers=admin_headers,
            json={"display_name": "Allowed Study Group", "auto_reply_enabled": True},
        )
        r_grp_on = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id,
                "evt-grp-on",
                conversation_identifier="Allowed Study Group",
                sender_display_name="Member A",
                is_group=True,
            ),
        )
        assert r_grp_on.json()["reply_decision"]["reason_code"] == ReplyReasonCode.REPLY_QUEUED.value

        # Global agent_paused -> AGENT_PAUSED
        tc.post("/api/v1/agent/pause?paused=true", headers=admin_headers)
        r_paused = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-global-paused", message_text="Anyone home?"),
        )
        assert r_paused.json()["status"] == "ignored_paused"
        assert r_paused.json()["reply_decision"]["reason_code"] == ReplyReasonCode.AGENT_PAUSED.value
        tc.post("/api/v1/agent/pause?paused=false", headers=admin_headers)

        # Device paused -> AGENT_PAUSED
        tc.post("/api/v1/bridge/pause", headers=dev_headers, json={"paused": True})
        r_dev_paused = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-dev-paused", message_text="Check paused"),
        )
        assert r_dev_paused.json()["reply_decision"]["reason_code"] == ReplyReasonCode.AGENT_PAUSED.value


def test_ai_timeout_invalid_response_and_retry_without_losing_event(db_url: str) -> None:
    settings = Settings(
        app_env="test",
        agent_api_token=TEST_API_TOKEN,
        database_url=db_url,
        enable_bridge_auto_reply=True,
    )
    app_timeout = create_app(settings_override=settings)
    app_timeout.dependency_overrides[get_llm_provider] = lambda: _FailingLLMProvider(
        LLMProviderError(
            "Timed out",
            error_category=LLMErrorCategory.TIMEOUT,
            retryable=True,
            status_code=504,
        )
    )
    with TestClient(app_timeout) as tc:
        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}
        r_to = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-retry-after-timeout", trace_id="tr-timeout-1"),
        )
        assert r_to.status_code == 504
        body = r_to.json()
        assert body["trace_id"] == "tr-timeout-1"
        assert body["reply_decision"]["reason_code"] == ReplyReasonCode.AI_PROVIDER_TIMEOUT.value
        assert body["processing_stage"] == "RETRYABLE_FAILURE"

    # Retrying the exact same event_id after AI recovers MUST NOT return EVENT_DUPLICATE — it must process and queue reply
    app_ok = create_app(settings_override=settings)
    app_ok.dependency_overrides[get_llm_provider] = lambda: RecordingStubLLMProvider(
        [LLMResult(content="Recovered cleanly after timeout!")]
    )
    with TestClient(app_ok) as tc:
        r_rec = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-retry-after-timeout", trace_id="tr-timeout-1"),
        )
        assert r_rec.status_code == 200
        body_ok = r_rec.json()
        assert body_ok["status"] == "processed"
        assert body_ok["reply_decision"]["reason_code"] == ReplyReasonCode.REPLY_QUEUED.value
        assert body_ok["pending_reply_id"] is not None

    # Invalid LLM response classification -> AI_RESPONSE_INVALID
    app_invalid = create_app(settings_override=settings)
    app_invalid.dependency_overrides[get_llm_provider] = lambda: _FailingLLMProvider(
        LLMProviderError(
            "No choices",
            error_category=LLMErrorCategory.INVALID_RESPONSE,
            retryable=False,
            status_code=502,
        )
    )
    with TestClient(app_invalid) as tc:
        r_inv = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-invalid-ai"),
        )
        assert r_inv.status_code == 502
        assert r_inv.json()["reply_decision"]["reason_code"] == ReplyReasonCode.AI_RESPONSE_INVALID.value


def test_duplicate_completed_reply_and_reply_state_transitions_and_restart_recovery(db_url: str) -> None:
    app = create_app(
        settings_override=Settings(
            app_env="test",
            agent_api_token=TEST_API_TOKEN,
            database_url=db_url,
            enable_bridge_auto_reply=True,
        )
    )
    app.dependency_overrides[get_llm_provider] = lambda: RecordingStubLLMProvider(
        [LLMResult(content="Here are your notes!")]
    )

    with TestClient(app) as tc:
        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}
        r1 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-lifecycle-1", trace_id="tr-life-1"),
        )
        assert r1.status_code == 200
        reply_id = r1.json()["pending_reply_id"]
        assert reply_id is not None

    # Simulate backend process restart before Android polls pending replies
    app_restarted = create_app(
        settings_override=Settings(
            app_env="test",
            agent_api_token=TEST_API_TOKEN,
            database_url=db_url,
            enable_bridge_auto_reply=True,
        )
    )
    with TestClient(app_restarted) as tc2:
        pending = tc2.get("/api/v1/bridge/replies/pending", headers=dev_headers)
        assert pending.status_code == 200
        rows = pending.json()
        assert len(rows) == 1
        assert rows[0]["reply_id"] == reply_id
        assert rows[0]["trace_id"] == "tr-life-1"
        assert rows[0]["lifecycle_state"] == "AVAILABLE"

        # Transition AVAILABLE -> DISPATCHING -> DISPATCHED
        d1 = tc2.post(
            f"/api/v1/bridge/replies/{reply_id}/outcome",
            headers=dev_headers,
            json={"status": "dispatching"},
        )
        assert d1.status_code == 200
        assert d1.json()["lifecycle_state"] == "DISPATCHING"

        d2 = tc2.post(
            f"/api/v1/bridge/replies/{reply_id}/outcome",
            headers=dev_headers,
            json={"status": "accepted"},
        )
        assert d2.status_code == 200
        assert d2.json()["lifecycle_state"] == "DISPATCHED"

        # Terminal state DISPATCHED cannot be overwritten back to expired/failed -> 409 Conflict
        d_invalid = tc2.post(
            f"/api/v1/bridge/replies/{reply_id}/outcome",
            headers=dev_headers,
            json={"status": "expired"},
        )
        assert d_invalid.status_code == 409

        # Duplicate event retry after DISPATCHED must NOT return pending_reply_id or create a duplicate
        dup_done = tc2.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-lifecycle-1"),
        )
        assert dup_done.status_code == 200
        assert dup_done.json()["status"] == "duplicate"
        assert dup_done.json()["reply_decision"]["reason_code"] == ReplyReasonCode.EVENT_DUPLICATE.value
        assert dup_done.json()["pending_reply_id"] is None


def test_database_read_and_write_failures_distinguished_with_503(db_url: str) -> None:
    app = create_app(
        settings_override=Settings(
            app_env="test",
            agent_api_token=TEST_API_TOKEN,
            database_url=db_url,
            enable_bridge_auto_reply=True,
        )
    )
    app.dependency_overrides[get_llm_provider] = lambda: RecordingStubLLMProvider(
        [LLMResult(content="Should roll back safely")]
    )
    with TestClient(app) as tc:
        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}

        # 1. Read failure on idempotency check
        with patch.object(
            BridgeRepository,
            "get_processed_event",
            side_effect=OperationalError("stmt", {}, Exception("connection reset")),
        ):
            r_read = tc.post(
                "/api/v1/bridge/events",
                headers=dev_headers,
                json=_event_payload(dev_id, "evt-db-read-err"),
            )
            assert r_read.status_code == 503
            assert r_read.json()["reply_decision"]["reason_code"] == ReplyReasonCode.DATABASE_READ_FAILED.value

        # 2. Write failure on atomic persist
        with patch.object(
            BridgeRepository,
            "record_event_and_optional_reply",
            side_effect=OperationalError("stmt", {}, Exception("disk full")),
        ):
            r_write = tc.post(
                "/api/v1/bridge/events",
                headers=dev_headers,
                json=_event_payload(dev_id, "evt-db-write-err"),
            )
            assert r_write.status_code == 503
            assert r_write.json()["reply_decision"]["reason_code"] == ReplyReasonCode.DATABASE_WRITE_FAILED.value

        # Verify event was NOT left behind as processed after write failure
        engine = create_db_engine(db_url)
        with create_session_factory(engine)() as db:
            assert db.get(ProcessedEventModel, f"{dev_id}:evt-db-write-err") is None
        engine.dispose()


def test_health_readiness_metrics_and_diagnostics_endpoints(db_url: str) -> None:
    metrics.reset()
    admin_headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}
    app = create_app(
        settings_override=Settings(
            app_env="test",
            agent_api_token=TEST_API_TOKEN,
            database_url=db_url,
            sarvam_api_key="dummy-key-for-readiness-test",
            llm_provider="sarvam",
            enable_bridge_auto_reply=True,
        )
    )
    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    record_worker_heartbeat_if_due(sf, last_recorded_monotonic=0.0)
    engine.dispose()

    with TestClient(app) as tc:
        assert tc.get("/health/live").status_code == 200
        assert tc.get("/health").status_code == 200
        assert tc.get("/health/ready").status_code == 200

        # When DB is unreachable, /health and /health/ready MUST return 503 while /health/live stays 200
        with patch("app.api.routes.check_database_connection", return_value=False):
            assert tc.get("/health").status_code == 503
            assert tc.head("/health").status_code == 503
            assert tc.get("/health/ready").status_code == 503
            assert tc.get("/health/live").status_code == 200

        diag = tc.get("/api/v1/diagnostics", headers=admin_headers)
        assert diag.status_code == 200
        diag_json = diag.json()
        assert diag_json["worker_status"] == "running"
        assert "dummy-key-for-readiness-test" not in diag.text

        m_resp = tc.get("/api/v1/metrics", headers=admin_headers)
        assert m_resp.status_code == 200
        assert "pending_replies_count" in m_resp.json()["gauges"]


def test_sarvam_provider_retries_timeout_and_classifies_errors() -> None:
    provider = SarvamAIProvider(api_key="test-key", max_retries=1)
    call_count = {"n": 0}

    class _MockChoice:
        finish_reason = "stop"

        class message:
            content = "Recovered reply"
            tool_calls = None

    class _MockResp:
        model = "sarvam-105b"
        choices = [_MockChoice()]

    def _flaky_call(**_kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise httpx.ReadTimeout("timeout")
        return _MockResp()

    with patch.object(provider._client.chat, "completions", side_effect=_flaky_call):
        with patch.object(SarvamAIProvider, "_backoff_sleep", return_value=None):
            res = provider.generate([LLMMessage(role="user", content="Hi")])
            assert res.content == "Recovered reply"
            assert call_count["n"] == 2

    # Persistent timeout raises classified AI_PROVIDER_TIMEOUT (504, retryable)
    with patch.object(provider._client.chat, "completions", side_effect=httpx.ReadTimeout("timeout")):
        with patch.object(SarvamAIProvider, "_backoff_sleep", return_value=None):
            with pytest.raises(LLMProviderError) as exc_info:
                provider.generate([LLMMessage(role="user", content="Hi")])
            assert exc_info.value.error_category == LLMErrorCategory.TIMEOUT
            assert exc_info.value.retryable is True
            assert exc_info.value.status_code == 504


@pytest.mark.skipif(
    not Settings().sarvam_api_key.get_secret_value().strip(),
    reason="Live Sarvam test requires SARVAM_API_KEY.",
)
def test_live_sarvam_latency_and_timeout_resilience() -> None:
    """Measure live Sarvam latency on valid call and verify real ultra-low timeout classification."""
    import time as _time

    api_key = Settings().sarvam_api_key.get_secret_value()
    live_ok = SarvamAIProvider(api_key=api_key, timeout_seconds=30.0, max_retries=1)
    t0 = _time.perf_counter()
    res = live_ok.generate([LLMMessage(role="user", content="Reply with one word: OK")])
    elapsed = _time.perf_counter() - t0
    assert (res.content or "").strip() != ""
    assert elapsed > 0.0

    # Real HTTP timeout with ultra-short 1ms deadline triggers classified AI_PROVIDER_TIMEOUT
    live_to = SarvamAIProvider(api_key=api_key, timeout_seconds=0.001, max_retries=0)
    with pytest.raises(LLMProviderError) as exc_info:
        live_to.generate([LLMMessage(role="user", content="Hello")])
    assert exc_info.value.error_category == LLMErrorCategory.TIMEOUT
    assert exc_info.value.retryable is True
    assert exc_info.value.status_code == 504
