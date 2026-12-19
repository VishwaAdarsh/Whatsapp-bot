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
from app.db.models import AuditLogModel, MessageModel, ProcessedEventModel, ReplyInstructionModel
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

        # Distinct legitimate messages within 5s MUST BOTH queue replies independently (no conversation-wide cooldown)
        r_ok1 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-burst-1", message_text="Hii"),
        )
        assert r_ok1.json()["reply_decision"]["reason_code"] == ReplyReasonCode.REPLY_QUEUED.value
        assert r_ok1.json()["pending_reply_id"] is not None

        r_ok2 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(dev_id, "evt-burst-2", message_text="How are you?"),
        )
        assert r_ok2.json()["reply_decision"]["reason_code"] == ReplyReasonCode.REPLY_QUEUED.value
        assert r_ok2.json()["pending_reply_id"] is not None
        assert r_ok2.json()["pending_reply_id"] != r_ok1.json()["pending_reply_id"]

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


def test_concurrent_identical_event_race_and_integrity_recovery(db_url: str) -> None:
    """Verify duplicate concurrent events create only one logical reply and IntegrityError recovers cleanly."""
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy.exc import IntegrityError
    from app.db.models import MessageModel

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
            LLMResult(content="First single response!"),
            LLMResult(content="Winner response from IntegrityError path!"),
        ]
    )
    app.dependency_overrides[get_llm_provider] = lambda: stub

    with TestClient(app) as tc:
        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}

        # 1. Parallel submissions of the same event_id serialize cleanly via per-event lock
        payload = _event_payload(dev_id, "evt-race-same", message_text="Hello race")
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(lambda: tc.post("/api/v1/bridge/events", headers=dev_headers, json=payload).json())
            f2 = pool.submit(lambda: tc.post("/api/v1/bridge/events", headers=dev_headers, json=payload).json())
            res1, res2 = f1.result(), f2.result()

        statuses = sorted([res1["status"], res2["status"]])
        assert statuses == ["duplicate", "processed"]
        assert res1["pending_reply_id"] is not None
        assert res1["pending_reply_id"] == res2["pending_reply_id"]

        engine = create_db_engine(db_url)
        with create_session_factory(engine)() as db:
            replies = db.scalars(
                select(ReplyInstructionModel).where(ReplyInstructionModel.event_id == "evt-race-same")
            ).all()
            msgs = db.scalars(
                select(MessageModel).where(MessageModel.content == "Hello race")
            ).all()
            assert len(replies) == 1
            assert len(msgs) == 1

            # 2. Cross-worker IntegrityError fallback returns winner's reply instead of 503
            BridgeRepository(db).record_event_and_optional_reply(
                idempotency_key=f"{dev_id}:evt-cross-worker",
                device_id=dev_id,
                event_id="evt-cross-worker",
                event_type="notification_posted",
                status="processed",
                session_id=replies[0].session_id,
                trace_id="tr-winner-1",
                processing_stage="REPLY_QUEUED",
                decision_status="queued",
                decision_reason_code="REPLY_QUEUED",
                reply_conversation_identifier="+919876543210",
                reply_text="Winner reply already committed!",
            )
        engine.dispose()

        # Simulate pre-check missing row (race window) followed by DB UniqueViolation on insert
        real_get = BridgeRepository.get_processed_event
        calls = {"n": 0}

        def _racy_get(self, idem_key):
            calls["n"] += 1
            if calls["n"] == 1:
                return None  # Pretend concurrent worker committed right after this read
            return real_get(self, idem_key)

        with patch.object(BridgeRepository, "get_processed_event", _racy_get):
            with patch.object(
                BridgeRepository,
                "record_event_and_optional_reply",
                side_effect=IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed")),
            ):
                r_int = tc.post(
                    "/api/v1/bridge/events",
                    headers=dev_headers,
                    json=_event_payload(dev_id, "evt-cross-worker", message_text="Race message"),
                )
        assert r_int.status_code == 200
        assert r_int.json()["status"] == "duplicate"
        assert r_int.json()["pending_reply_text"] == "Winner reply already committed!"
        assert r_int.json()["trace_id"] == "tr-winner-1"


def test_intent_classifier_section11_inputs_and_malformed_fallback() -> None:
    """Verify IntentClassifier classifies Section 11 inputs cleanly and handles malformed JSON safely."""
    from app.intelligence.classifier import IntentClassifier
    from app.schemas.intelligence import IntentCategory

    # 1. Deterministic fast heuristic checks (used on live WhatsApp notifications & parse recovery)
    h_hello = IntentClassifier.classify_fast_heuristic("Hello", recent_context=[])
    h_hii = IntentClassifier.classify_fast_heuristic("Hii", recent_context=[])
    h_forage = IntentClassifier.classify_fast_heuristic("Do you know about Forage?", recent_context=[])
    h_tell_ctx = IntentClassifier.classify_fast_heuristic(
        "Tell me",
        recent_context=["user: Do you know about Forage?", "assistant: Yes, Forage is a job simulation platform."],
    )
    h_yes_ctx = IntentClassifier.classify_fast_heuristic(
        "Yes",
        recent_context=["assistant: Want details about Forage?"],
    )
    h_python = IntentClassifier.classify_fast_heuristic("What is Python?", recent_context=[])

    assert h_hello.intent == IntentCategory.GREETING
    assert h_hii.intent == IntentCategory.GREETING
    assert h_forage.intent == IntentCategory.GENERAL_QUESTION
    assert h_forage.requires_clarification is False
    assert h_tell_ctx.intent == IntentCategory.FOLLOW_UP and h_tell_ctx.requires_clarification is False
    assert h_yes_ctx.intent == IntentCategory.FOLLOW_UP and h_yes_ctx.requires_clarification is False
    assert h_python.intent == IntentCategory.GENERAL_QUESTION

    # 2. Full LLM JSON classification + malformed JSON fallback
    stub = RecordingStubLLMProvider(
        [
            LLMResult(content='{"intent":"GREETING","confidence":0.95,"requires_clarification":false}'),
            LLMResult(content='{"intent":"GENERAL_QUESTION","confidence":0.92,"extracted_action":"Forage","requires_clarification":false}'),
            LLMResult(content="corrupted non-json output"),  # "Tell me" with context should still recover cleanly
        ]
    )
    cls = IntentClassifier(stub, confidence_threshold=0.65)
    c1 = cls.classify("Hello")
    c2 = cls.classify("Do you know about Forage?")
    c3 = cls.classify("Tell me", recent_context=["user: Do you know about Forage?"])

    assert c1.intent == IntentCategory.GREETING
    assert c2.intent == IntentCategory.GENERAL_QUESTION
    assert c2.extracted_action == "Forage"
    assert c3.intent == IntentCategory.FOLLOW_UP
    assert c3.requires_clarification is False


def test_forage_conversation_prompt_structure_and_contact_isolation(db_url: str) -> None:
    """Verify Turn 2+ avoids repeating SYBMS menus, isolates contacts, and keeps Forage context intact."""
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
            LLMResult(content="Yes! Forage is a platform offering free virtual job simulations from top companies."),
            LLMResult(content="Sure — Forage lets you complete short real-world tasks to build skills and certificates."),
            LLMResult(content="Hii! How can I help you today?"),
        ]
    )
    app.dependency_overrides[get_llm_provider] = lambda: stub

    with TestClient(app) as tc:
        admin_headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}
        # Seed owner's full SYBMS welcome intro and situation rule
        assert tc.post(
            "/api/v1/admin/welcome-intro",
            headers=admin_headers,
            json={
                "intro_text": (
                    "Hey there! I'm Kaju!\n"
                    "I'm Simran's personal WhatsApp assistant.\n"
                    "Currently, I can assist you with these six subjects:\n"
                    "1. Personality Development\n"
                    "2. Logistics & Supply Chain Management\n"
                    "6. Organizational Behaviour\n"
                    "So, tell me! Which subject do you have a query about?"
                )
            },
        ).status_code == 200
        assert tc.post(
            "/api/v1/admin/situation",
            headers=admin_headers,
            json={
                "situation": (
                    "SUBJECT SELECTION RULE: Display all six SYBMS Semester 4 subjects. "
                    "Do not force the student to select a subject if they have a different question."
                )
            },
        ).status_code == 200

        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}

        # Turn 1 Contact A ("Hello") -> deterministic welcome intro
        t1 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id, "f-1", conversation_identifier="ContactA", sender_display_name="ContactA", message_text="Hello"
            ),
        )
        assert "Hey there! I'm Kaju!" in t1.json()["pending_reply_text"]

        # Turn 2 Contact A ("Do you know about Forage?") -> must NOT re-inject full 6-subject menu
        t2 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id, "f-2", conversation_identifier="ContactA", sender_display_name="ContactA", message_text="Do you know about Forage?"
            ),
        )
        assert t2.status_code == 200
        sys_prompt_t2 = stub.recorded_messages[0][0].content or ""
        assert "SUBSEQUENT MESSAGE RULE" in sys_prompt_t2
        assert "6. Organizational Behaviour" not in sys_prompt_t2
        assert "DIRECT QUESTION ANSWERING" in sys_prompt_t2
        assert "NO UNRELATED ACADEMIC FALLBACK" in sys_prompt_t2

        # Turn 3 Contact A ("Tell me") within 5s -> chronological Forage history included, not blocked
        t3 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id, "f-3", conversation_identifier="ContactA", sender_display_name="ContactA", message_text="Tell me"
            ),
        )
        assert t3.status_code == 200
        assert t3.json()["reply_decision"]["reason_code"] == ReplyReasonCode.REPLY_QUEUED.value
        prompt_t3 = "\n".join(m.content or "" for m in stub.recorded_messages[1])
        assert "Do you know about Forage?" in prompt_t3
        assert "virtual job simulations" in prompt_t3

        # Separate Contact B ("Hii") -> completely isolated session, must NOT see Forage from Contact A
        tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id, "fb-1", conversation_identifier="ContactB", sender_display_name="ContactB", message_text="Hii"
            ),
        )
        tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id, "fb-2", conversation_identifier="ContactB", sender_display_name="ContactB", message_text="How are you?"
            ),
        )
        prompt_b = "\n".join(m.content or "" for m in stub.recorded_messages[2])
        assert "Forage" not in prompt_b
        assert "ContactA" not in prompt_b


@pytest.mark.skipif(
    not Settings().sarvam_api_key.get_secret_value().strip(),
    reason="Live Sarvam test requires SARVAM_API_KEY.",
)
def test_live_sarvam_forage_conversation_and_classifier(db_url: str) -> None:
    """Verify live Sarvam-105B passes Section 11 classification and the Forage multi-turn regression."""
    from app.agent.orchestrator import AgentOrchestrator
    from app.db.intelligence_repository import IntelligenceRepository
    from app.db.repository import SessionRepository
    from app.intelligence.classifier import IntentClassifier
    from app.intelligence.contact_resolver import ContactResolver
    from app.intelligence.memory_service import MemoryService
    from app.schemas.agent import NormalizedInput
    from app.schemas.intelligence import IntentCategory
    from app.tools.datetime_tool import build_default_tool_registry

    api_key = Settings().sarvam_api_key.get_secret_value()
    llm = SarvamAIProvider(api_key=api_key, timeout_seconds=30.0, max_retries=1)
    cls = IntentClassifier(llm, confidence_threshold=0.65)

    # 1. Section 11 classifier checks against live Sarvam
    assert cls.classify("Hello", is_untrusted_external=True).intent == IntentCategory.GREETING
    assert cls.classify("Hii", is_untrusted_external=True).intent == IntentCategory.GREETING
    c_forage = cls.classify("Do you know about Forage?", is_untrusted_external=True)
    assert c_forage.intent in (IntentCategory.GENERAL_QUESTION, IntentCategory.INFORMATION_REQUEST)
    assert c_forage.requires_clarification is False

    c_python = cls.classify("What is Python?", is_untrusted_external=True)
    assert c_python.intent in (IntentCategory.GENERAL_QUESTION, IntentCategory.INFORMATION_REQUEST)

    c_tell = cls.classify(
        "Tell me",
        recent_context=["user: Do you know about Forage?", "assistant: Yes, Forage offers virtual job simulations."],
        is_untrusted_external=True,
    )
    assert c_tell.intent in (IntentCategory.FOLLOW_UP, IntentCategory.INFORMATION_REQUEST)
    assert c_tell.requires_clarification is False

    c_yes = cls.classify(
        "Yes",
        recent_context=["assistant: Would you like me to explain how Forage works?"],
        is_untrusted_external=True,
    )
    assert c_yes.intent in (IntentCategory.FOLLOW_UP, IntentCategory.REPLY_REQUEST)
    assert c_yes.requires_clarification is False

    # 2. Live multi-turn Forage regression even with owner SYBMS intro & situation rule seeded
    engine = create_db_engine(db_url)
    with create_session_factory(engine)() as db:
        intel = IntelligenceRepository(db)
        intel.upsert_memory(
            user_id="owner",
            category="USER_PREFERENCE",
            content=(
                "FIRST_MESSAGE_INTRO:\nHey there! I'm Kaju!\n"
                "I'm Simran's personal WhatsApp assistant.\n"
                "I'm specially designed to assist SYBMS Semester 4 students.\n"
                "Currently, I can assist you with these six subjects:\n"
                "1. Personality Development\n2. Logistics & Supply Chain Management\n3. Hindi\n"
                "4. Artificial Intelligence\n5. Money Laundering (Law)\n6. Organizational Behaviour\n"
                "So, tell me! Which subject do you have a query about?"
            ),
            source_type="user_stated",
            confidence=1.0,
        )
        intel.upsert_memory(
            user_id="owner",
            category="USER_PREFERENCE",
            content=(
                "CURRENT_SITUATION: SUBJECT SELECTION RULE\n"
                "Display all six SYBMS Semester 4 subjects. "
                "Do not force the student to select a subject if they have a different question."
            ),
            source_type="user_stated",
            confidence=1.0,
        )

        orch = AgentOrchestrator(
            repository=SessionRepository(db),
            llm_provider=llm,
            tool_registry=build_default_tool_registry(),
            classifier=cls,
            contact_resolver=ContactResolver(db),
            memory_service=MemoryService(intel),
            intel_repository=intel,
        )

        r1 = orch.handle_turn(
            NormalizedInput(
                channel="whatsapp_android",
                external_user_id="ForageTestUser",
                message="Hello",
                metadata={"event_type": "notification_posted"},
            )
        )
        assert "Kaju" in r1.reply

        r2 = orch.handle_turn(
            NormalizedInput(
                session_id=r1.session_id,
                channel="whatsapp_android",
                external_user_id="ForageTestUser",
                message="Do you know about Forage?",
                metadata={"event_type": "notification_posted"},
            )
        )
        r2_lower = r2.reply.lower()
        assert "forage" in r2_lower
        assert "link mil gaya" not in r2_lower
        assert "external links" not in r2_lower
        assert "organizational behaviour" not in r2_lower

        r3 = orch.handle_turn(
            NormalizedInput(
                session_id=r1.session_id,
                channel="whatsapp_android",
                external_user_id="ForageTestUser",
                message="Tell me",
                metadata={"event_type": "notification_posted"},
            )
        )
        r3_lower = r3.reply.lower()
        assert any(k in r3_lower for k in ("forage", "simulation", "virtual", "company", "experience", "internship"))
        assert "link mil gaya" not in r3_lower
        assert "organizational behaviour" not in r3_lower
    engine.dispose()


def test_call_ringing_notifications_ignored_without_calling_llm(db_url: str) -> None:
    metrics.reset()
    llm = RecordingStubLLMProvider([LLMResult(content="Should never be called")])
    app = create_app(
        settings_override=Settings(
            app_env="test",
            agent_api_token=TEST_API_TOKEN,
            database_url=db_url,
            enable_bridge_auto_reply=True,
        )
    )
    app.dependency_overrides[get_llm_provider] = lambda: llm
    with TestClient(app) as tc:
        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}
        for idx, text in enumerate(["Calling…", "Calling...", "Ringing…", "Ringing...", "WhatsApp voice call"]):
            res = tc.post(
                "/api/v1/bridge/events",
                headers=dev_headers,
                json=_event_payload(dev_id, f"evt-call-{idx}", message_text=text, conversation_identifier="Vansh"),
            )
            assert res.status_code == 200
            body = res.json()
            assert body["status"] == "ignored_non_text"
            assert body["reply_decision"]["reason_code"] == ReplyReasonCode.NON_TEXT_EVENT.value
            assert body["pending_reply_id"] is None
    assert llm.recorded_messages == []


def test_unsent_skipped_replies_excluded_from_external_follow_up_context(db_url: str) -> None:
    metrics.reset()
    llm = RecordingStubLLMProvider(
        [
            LLMResult(content="Ghost draft reply never sent to WhatsApp"),
            LLMResult(content="Hello! Let me help you with that question."),
        ]
    )
    app = create_app(
        settings_override=Settings(
            app_env="test",
            agent_api_token=TEST_API_TOKEN,
            database_url=db_url,
            enable_bridge_auto_reply=True,
        )
    )
    app.dependency_overrides[get_llm_provider] = lambda: llm
    with TestClient(app) as tc:
        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}

        # Turn 1 has no ReplyAction -> SKIPPED (NO_REPLY_ACTION); assistant draft must be tagged delivered_to_channel=False
        r1 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id,
                "evt-skip-hist-1",
                conversation_identifier="Reserve",
                sender_display_name="Reserve",
                message_text="Hello",
                available_reply_actions=[],
            ),
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["reply_decision"]["status"] == "skipped"
        assert b1["reply_decision"]["reason_code"] == ReplyReasonCode.NO_REPLY_ACTION.value
        assert b1["pending_reply_id"] is None

        # Turn 2 has a valid ReplyAction -> must NOT see Turn 1's unsent ghost draft or treat it as already answered
        r2 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id,
                "evt-skip-hist-2",
                conversation_identifier="Reserve",
                sender_display_name="Reserve",
                message_text="Tell me about this",
            ),
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["reply_decision"]["status"] == "queued"
        assert b2["pending_reply_id"] is not None

    assert len(llm.recorded_messages) == 2
    turn2_prompt_msgs = llm.recorded_messages[1]
    assert not any("Ghost draft reply" in (m.content or "") for m in turn2_prompt_msgs)
    assert "FIRST MESSAGE RULE" in (turn2_prompt_msgs[0].content or "")

    engine = create_db_engine(db_url)
    with create_session_factory(engine)() as db:
        rows = list(db.scalars(select(MessageModel).order_by(MessageModel.created_at)).all())
        assistant_rows = [m for m in rows if m.role == "assistant"]
        assert len(assistant_rows) == 2
        assert assistant_rows[0].metadata_json["delivered_to_channel"] is False
        assert assistant_rows[0].metadata_json["skip_reason"] == ReplyReasonCode.NO_REPLY_ACTION.value
        assert assistant_rows[1].metadata_json["delivered_to_channel"] is True
    engine.dispose()


def test_diagnostics_exposes_event_timestamp_and_delivery_lag_seconds(db_url: str) -> None:
    metrics.reset()
    llm = RecordingStubLLMProvider([LLMResult(content="Got it!")])
    app = create_app(
        settings_override=Settings(
            app_env="test",
            agent_api_token=TEST_API_TOKEN,
            database_url=db_url,
            enable_bridge_auto_reply=True,
        )
    )
    app.dependency_overrides[get_llm_provider] = lambda: llm
    past_ts = (datetime.now(timezone.utc) - timedelta(seconds=42)).isoformat()
    with TestClient(app) as tc:
        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}
        res = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json=_event_payload(
                dev_id,
                "evt-lag-1",
                trace_id="tr-lag-check",
                event_timestamp=past_ts,
                message_text="Checking lag",
            ),
        )
        assert res.status_code == 200

        diag = tc.get("/api/v1/diagnostics", headers={"Authorization": f"Bearer {TEST_API_TOKEN}"})
        assert diag.status_code == 200
        entries = diag.json()["recent_event_decisions"]
        match = next((e for e in entries if e["trace_id"] == "tr-lag-check"), None)
        assert match is not None
        assert match["event_timestamp_utc"] is not None
        assert isinstance(match["delivery_lag_seconds"], (int, float))
        assert match["delivery_lag_seconds"] >= 35.0
