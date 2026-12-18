"""Tests for Phase 2 device pairing, authentication, bridge events, and reply outcomes."""

from __future__ import annotations

import time
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.api.deps import get_llm_provider
from app.config import Settings
from app.db.models import ReplyInstructionModel
from app.db.session import create_db_engine, create_session_factory
from app.llm.base import LLMResult
from app.main import create_app
from tests.conftest import RecordingStubLLMProvider, TEST_API_TOKEN


def _pair_test_device(tc: TestClient) -> tuple[str, str]:
    admin_headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}
    code_resp = tc.post(
        "/api/v1/devices/pairing-codes",
        headers=admin_headers,
        json={"device_name": "Samsung Galaxy A16", "ttl_minutes": 10},
    )
    assert code_resp.status_code == 200
    pairing_code = code_resp.json()["pairing_code"]

    pair_resp = tc.post(
        "/api/v1/bridge/pair",
        json={
            "pairing_code": pairing_code,
            "device_name": "Samsung Galaxy A16",
            "os_version": "Android 14",
            "app_version": "0.1.0",
        },
    )
    assert pair_resp.status_code == 200
    data = pair_resp.json()

    # Single-use pairing code cannot be reused
    reuse_resp = tc.post(
        "/api/v1/bridge/pair",
        json={"pairing_code": pairing_code, "device_name": "Attacker"},
    )
    assert reuse_resp.status_code == 401
    return data["device_id"], data["device_token"]


def test_device_pairing_auth_rotation_and_revocation(db_url: str) -> None:
    settings = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    app = create_app(settings_override=settings)
    with TestClient(app) as tc:
        device_id, token = _pair_test_device(tc)
        headers = {
            "X-Device-Id": device_id,
            "Authorization": f"Bearer {token}",
            "X-Timestamp": str(int(time.time())),
        }

        status_resp = tc.get("/api/v1/bridge/status", headers=headers)
        assert status_resp.status_code == 200
        assert status_resp.json()["is_active"] is True

        # Replay timestamp outside 300s window is rejected
        stale_headers = {**headers, "X-Timestamp": str(int(time.time()) - 600)}
        assert tc.get("/api/v1/bridge/status", headers=stale_headers).status_code == 401

        # Token rotation invalidates old token
        rot_resp = tc.post("/api/v1/bridge/token/rotate", headers=headers)
        assert rot_resp.status_code == 200
        new_token = rot_resp.json()["device_token"]
        assert tc.get("/api/v1/bridge/status", headers=headers).status_code == 403

        new_headers = {
            "X-Device-Id": device_id,
            "Authorization": f"Bearer {new_token}",
            "X-Timestamp": str(int(time.time())),
        }
        assert tc.get("/api/v1/bridge/status", headers=new_headers).status_code == 200

        # Admin revocation blocks device
        rev_resp = tc.post(
            f"/api/v1/devices/{device_id}/revoke",
            headers={"Authorization": f"Bearer {TEST_API_TOKEN}"},
        )
        assert rev_resp.status_code == 200
        assert rev_resp.json()["is_active"] is False
        assert tc.get("/api/v1/bridge/status", headers=new_headers).status_code == 403


def test_bridge_event_idempotency_pause_redacted_and_orchestrator(db_url: str) -> None:
    settings = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_llm_provider] = lambda: RecordingStubLLMProvider(
        [
            LLMResult(
                content='{"intent":"REMINDER_REQUEST","confidence":0.9}',
                model="test-model",
                provider="test_double",
            ),
            LLMResult(content="Noted from WhatsApp.", model="test-model", provider="test_double"),
        ]
    )
    with TestClient(app) as tc:
        device_id, token = _pair_test_device(tc)
        headers = {
            "X-Device-Id": device_id,
            "Authorization": f"Bearer {token}",
            "X-Timestamp": str(int(time.time())),
        }

        event_payload = {
            "event_id": "evt-001",
            "device_id": device_id,
            "source_application": "com.whatsapp",
            "conversation_identifier": "Rahul",
            "sender_display_name": "Rahul",
            "message_text": "Remind me to call tomorrow",
            "event_timestamp": datetime.now(timezone.utc).isoformat(),
            "event_type": "notification_posted",
            "is_group": False,
            "is_redacted": False,
            "available_reply_actions": [{"action_key": "reply", "title": "Reply"}],
        }

        r1 = tc.post("/api/v1/bridge/events", headers=headers, json=event_payload)
        assert r1.status_code == 200
        assert r1.json()["status"] == "processed"
        assert r1.json()["session_id"] is not None

        # Duplicate retry is idempotent
        r_dup = tc.post("/api/v1/bridge/events", headers=headers, json=event_payload)
        assert r_dup.status_code == 200
        assert r_dup.json()["status"] == "duplicate"

        # Redacted notification is ignored without calling LLM
        r_red = tc.post(
            "/api/v1/bridge/events",
            headers=headers,
            json={**event_payload, "event_id": "evt-002", "is_redacted": True, "message_text": None},
        )
        assert r_red.status_code == 200
        assert r_red.json()["status"] == "ignored_non_text"

        # Pausing bridge stops event processing
        tc.post("/api/v1/bridge/pause", headers=headers, json={"paused": True})
        r_paused = tc.post(
            "/api/v1/bridge/events",
            headers=headers,
            json={**event_payload, "event_id": "evt-003"},
        )
        assert r_paused.status_code == 200
        assert r_paused.json()["status"] == "ignored_paused"


def test_bridge_reply_pending_and_outcome_reporting(db_url: str) -> None:
    settings = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    app = create_app(settings_override=settings)
    with TestClient(app) as tc:
        device_id, token = _pair_test_device(tc)
        headers = {
            "X-Device-Id": device_id,
            "Authorization": f"Bearer {token}",
            "X-Timestamp": str(int(time.time())),
        }

        # Seed a pending reply instruction in DB
        engine = create_db_engine(db_url)
        db = create_session_factory(engine)()
        try:
            reply = ReplyInstructionModel(
                device_id=device_id,
                conversation_identifier="Rahul",
                reply_text="On my way!",
                status="pending",
            )
            db.add(reply)
            db.commit()
            db.refresh(reply)
            reply_id = reply.id
        finally:
            db.close()
            engine.dispose()

        pending = tc.get("/api/v1/bridge/replies/pending", headers=headers)
        assert pending.status_code == 200
        assert len(pending.json()) == 1
        assert pending.json()[0]["reply_id"] == reply_id

        outcome = tc.post(
            f"/api/v1/bridge/replies/{reply_id}/outcome",
            headers=headers,
            json={"status": "expired", "failure_reason": "PendingIntent canceled"},
        )
        assert outcome.status_code == 200
        assert outcome.json()["status"] == "expired"



def test_bridge_voice_ingest_poc_validation_and_audit(db_url: str) -> None:
    from app.api.deps import get_stt_provider, get_tts_provider
    from app.voice.stt_base import SpeechToTextProvider, STTResult

    class _StubSTT(SpeechToTextProvider):
        provider_name = "stub_stt"
        model_name = "stub-v1"

        def transcribe(self, audio_bytes: bytes, filename: str, codec: str, language_hint: str | None = None) -> STTResult:
            return STTResult(
                transcript="Rahul is coming tomorrow",
                detected_language="en-IN",
                confidence=0.95,
                is_uncertain=False,
                provider=self.provider_name,
                model=self.model_name,
            )

    settings = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_llm_provider] = lambda: RecordingStubLLMProvider(
        [
            LLMResult(content='{"intent":"STATEMENT","confidence":0.95}'),
            LLMResult(content="Noted."),
        ]
    )
    app.dependency_overrides[get_stt_provider] = lambda: _StubSTT()
    app.dependency_overrides[get_tts_provider] = lambda: None

    with TestClient(app) as tc:
        device_id, token = _pair_test_device(tc)
        headers = {
            "X-Device-Id": device_id,
            "Authorization": f"Bearer {token}",
            "X-Timestamp": str(int(time.time())),
        }

        # Valid .ogg voice note upload
        ok_resp = tc.post(
            "/api/v1/bridge/voice",
            headers=headers,
            files={"file": ("voice_note.ogg", b"OggS\x00\x02dummy-opus-bytes", "audio/ogg")},
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["status"] == "processed"
        assert body["transcript"] == "Rahul is coming tomorrow"
        assert body["device_id"] == device_id
        assert body["size_bytes"] > 0

        # Unsupported MIME rejected
        bad_mime = tc.post(
            "/api/v1/bridge/voice",
            headers=headers,
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        assert bad_mime.status_code == 415

        # Empty audio rejected
        empty_resp = tc.post(
            "/api/v1/bridge/voice",
            headers=headers,
            files={"file": ("empty.ogg", b"", "audio/ogg")},
        )
        assert empty_resp.status_code == 400



def test_bridge_opt_in_auto_reply_queues_pending_reply(db_url: str) -> None:
    settings = Settings(
        app_env="test",
        agent_api_token=TEST_API_TOKEN,
        database_url=db_url,
        enable_bridge_auto_reply=True,
    )
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_llm_provider] = lambda: RecordingStubLLMProvider(
        [
            LLMResult(content="Hello! Main aapki kaise madad kar sakta hoon?"),
        ]
    )
    with TestClient(app) as tc:
        device_id, token = _pair_test_device(tc)
        headers = {"X-Device-Id": device_id, "Authorization": f"Bearer {token}"}
        r = tc.post(
            "/api/v1/bridge/events",
            headers=headers,
            json={
                "event_id": "evt-reply-1",
                "device_id": device_id,
                "source_application": "com.whatsapp",
                "conversation_identifier": "Adarsh",
                "sender_display_name": "Adarsh",
                "message_text": "Hello",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "available_reply_actions": [{"action_key": "action_0", "title": "Reply"}],
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["pending_reply_id"] is not None
        assert "madad" in body["pending_reply_text"]
        assert body["conversation_identifier"] == "Adarsh"

        # Duplicate retry before reply outcome is reported must still recover pending reply
        dup = tc.post(
            "/api/v1/bridge/events",
            headers=headers,
            json={
                "event_id": "evt-reply-1",
                "device_id": device_id,
                "source_application": "com.whatsapp",
                "conversation_identifier": "Adarsh",
                "sender_display_name": "Adarsh",
                "message_text": "Hello",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "available_reply_actions": [{"action_key": "action_0", "title": "Reply"}],
            },
        )
        assert dup.status_code == 200
        dup_body = dup.json()
        assert dup_body["status"] == "duplicate"
        assert dup_body["pending_reply_id"] == body["pending_reply_id"]
        assert dup_body["pending_reply_text"] == body["pending_reply_text"]
