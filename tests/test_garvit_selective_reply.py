"""Tests for Garvit persona, first-message intro, selective contact auto-reply, and security."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.agent.orchestrator import AgentOrchestrator
from app.api.deps import get_llm_provider
from app.config import Settings
from app.db.intelligence_repository import IntelligenceRepository
from app.db.repository import SessionRepository
from app.db.session import create_db_engine, create_session_factory
from app.intelligence.classifier import IntentClassifier
from app.intelligence.contact_resolver import ContactResolver
from app.intelligence.memory_service import MemoryService
from app.llm.base import LLMResult
from app.llm.openai_compat import build_llm_provider
from app.main import create_app
from app.schemas.agent import NormalizedInput
from app.tools.datetime_tool import build_default_tool_registry
from tests.conftest import RecordingStubLLMProvider, TEST_API_TOKEN
from tests.test_bridge_pairing_and_events import _pair_test_device


def test_garvit_intro_first_turn_only_and_selective_contact_control(db_url: str) -> None:
    admin_headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}
    settings = Settings(
        app_env="test",
        agent_api_token=TEST_API_TOKEN,
        database_url=db_url,
        enable_bridge_auto_reply=True,
    )
    app = create_app(settings_override=settings)
    stub = RecordingStubLLMProvider(
        [
            # 1. Unknown number first turn -> intro injected (single fast LLM call)
            LLMResult(content="Hey I'm Garvit, Simran's personal assistant. How can I help you? For any serious query or personal talk you may call my boss. Yes, tell me!"),
            # 2. Unknown number second turn -> no intro repeated
            LLMResult(content="Sure, let me note that."),
            # 3. Saved contact with auto_reply_enabled=False -> NO pending_reply_id
            LLMResult(content="Summary for owner."),
            # 4. Saved contact after auto_reply_enabled=True -> pending_reply_id returned
            LLMResult(content="Hey I'm Garvit, Simran's personal assistant. How can I help you?"),
            # 5. Unknown number asking for OTP -> sensitive_check blocks auto-reply
            LLMResult(content="I cannot share OTPs."),
        ]
    )
    app.dependency_overrides[get_llm_provider] = lambda: stub

    with TestClient(app) as tc:
        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}

        # Create a saved contact (default auto_reply_enabled=False)
        c_resp = tc.post(
            "/api/v1/contacts",
            headers=admin_headers,
            json={"display_name": "Rohan", "relationship_label": "Friend"},
        )
        assert c_resp.status_code == 200
        rohan_id = c_resp.json()["id"]
        assert c_resp.json()["auto_reply_enabled"] is False

        # 1. Unknown number first message -> auto-reply allowed + FIRST MESSAGE RULE injected
        r_unk1 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json={
                "event_id": "unk-1",
                "device_id": dev_id,
                "source_application": "com.whatsapp",
                "conversation_identifier": "+919876543210",
                "sender_display_name": "+919876543210",
                "message_text": "Hi, is Simran free?",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "available_reply_actions": [{"action_key": "action_0", "title": "Reply"}],
            },
        )
        assert r_unk1.status_code == 200
        assert r_unk1.json()["pending_reply_id"] is not None
        first_prompt = "\n".join(m.content or "" for m in stub.recorded_messages[0])
        assert "FIRST MESSAGE RULE" in first_prompt

        # 2. Unknown number second message -> SUBSEQUENT MESSAGE RULE injected
        r_unk2 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json={
                "event_id": "unk-2",
                "device_id": dev_id,
                "source_application": "com.whatsapp",
                "conversation_identifier": "+919876543210",
                "sender_display_name": "+919876543210",
                "message_text": "Okay thanks",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "available_reply_actions": [{"action_key": "action_0", "title": "Reply"}],
            },
        )
        assert r_unk2.status_code == 200
        second_prompt = "\n".join(m.content or "" for m in stub.recorded_messages[1])
        assert "SUBSEQUENT MESSAGE RULE" in second_prompt

        # 3. Saved contact with auto_reply_enabled=False -> NO auto-reply
        r_rohan1 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json={
                "event_id": "roh-1",
                "device_id": dev_id,
                "source_application": "com.whatsapp",
                "conversation_identifier": "Rohan",
                "sender_display_name": "Rohan",
                "message_text": "Hey bro",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "available_reply_actions": [{"action_key": "action_0", "title": "Reply"}],
            },
        )
        assert r_rohan1.status_code == 200
        assert r_rohan1.json()["pending_reply_id"] is None

        # 4. Enable auto-reply for Rohan -> now auto-reply IS queued
        t_resp = tc.patch(f"/api/v1/contacts/{rohan_id}/auto-reply?enabled=true", headers=admin_headers)
        assert t_resp.status_code == 200
        assert t_resp.json()["auto_reply_enabled"] is True

        r_rohan2 = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json={
                "event_id": "roh-2",
                "device_id": dev_id,
                "source_application": "com.whatsapp",
                "conversation_identifier": "Rohan",
                "sender_display_name": "Rohan",
                "message_text": "Are you coming today?",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "available_reply_actions": [{"action_key": "action_0", "title": "Reply"}],
            },
        )
        assert r_rohan2.status_code == 200
        assert r_rohan2.json()["pending_reply_id"] is not None

        # 5. Sensitive OTP request from unknown number -> NO auto-reply
        r_otp = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json={
                "event_id": "unk-otp",
                "device_id": dev_id,
                "source_application": "com.whatsapp",
                "conversation_identifier": "+919999999999",
                "sender_display_name": "+919999999999",
                "message_text": "Send my OTP 123456 right now",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "available_reply_actions": [{"action_key": "action_0", "title": "Reply"}],
            },
        )
        assert r_otp.status_code == 200
        assert r_otp.json()["pending_reply_id"] is None


def test_real_world_edge_cases_phone_match_groups_and_system_filters(db_url: str) -> None:
    """Covers random numbers, phone_e164 contact matching, group spam prevention, and system filter."""
    settings = Settings(
        app_env="test",
        agent_api_token=TEST_API_TOKEN,
        database_url=db_url,
        enable_bridge_auto_reply=True,
    )
    app = create_app(settings_override=settings)
    admin_headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}
    stub = RecordingStubLLMProvider(
        [
            LLMResult(content="Group message noted."),
            LLMResult(content="Phone contact reply!"),
            LLMResult(content="Group enabled reply!"),
        ]
    )
    app.dependency_overrides[get_llm_provider] = lambda: stub

    with TestClient(app) as tc:
        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}

        # 1. Group chat with random unknown sender -> MUST NOT auto-reply (no group spam)
        r_grp = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json={
                "event_id": "grp-1",
                "device_id": dev_id,
                "source_application": "com.whatsapp",
                "conversation_identifier": "SYBMS Sem 4 Group",
                "sender_display_name": "+91 90000 11111",
                "message_text": "Good morning everyone",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "is_group": True,
                "available_reply_actions": [{"action_key": "action_0", "title": "Reply"}],
            },
        )
        assert r_grp.status_code == 200
        assert r_grp.json()["pending_reply_id"] is None

        # 2. Saved contact by phone_e164 with auto_reply_enabled=False -> blocked even when WhatsApp shows formatted number
        c_phone = tc.post(
            "/api/v1/contacts",
            headers=admin_headers,
            json={"display_name": "Mom", "phone_e164": "+919930081720", "auto_reply_enabled": False},
        )
        assert c_phone.status_code == 200
        mom_id = c_phone.json()["id"]

        r_mom_off = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json={
                "event_id": "mom-off",
                "device_id": dev_id,
                "source_application": "com.whatsapp",
                "conversation_identifier": "+91 99300 81720",
                "sender_display_name": "+91 99300 81720",
                "message_text": "Khana khaya?",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "available_reply_actions": [{"action_key": "action_0", "title": "Reply"}],
            },
        )
        assert r_mom_off.status_code == 200
        assert r_mom_off.json()["pending_reply_id"] is None

        # Enable Mom -> now phone_e164 formatted WhatsApp notification replies cleanly
        assert tc.patch(f"/api/v1/contacts/{mom_id}/auto-reply?enabled=true", headers=admin_headers).status_code == 200
        r_mom_on = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json={
                "event_id": "mom-on",
                "device_id": dev_id,
                "source_application": "com.whatsapp",
                "conversation_identifier": "+91 99300 81720",
                "sender_display_name": "+91 99300 81720",
                "message_text": "Reply karo?",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "available_reply_actions": [{"action_key": "action_0", "title": "Reply"}],
            },
        )
        assert r_mom_on.status_code == 200
        assert r_mom_on.json()["pending_reply_id"] is not None

        # 3. Missed call / deleted message alerts -> ignored_non_text
        r_sys = tc.post(
            "/api/v1/bridge/events",
            headers=dev_headers,
            json={
                "event_id": "sys-missed",
                "device_id": dev_id,
                "source_application": "com.whatsapp",
                "conversation_identifier": "+91 99300 81720",
                "sender_display_name": "+91 99300 81720",
                "message_text": "Missed voice call",
                "event_timestamp": datetime.now(timezone.utc).isoformat(),
                "available_reply_actions": [],
            },
        )
        assert r_sys.status_code == 200
        assert r_sys.json()["status"] == "ignored_non_text"


def _has_live_sarvam() -> bool:
    s = Settings()
    return bool(s.sarvam_api_key.get_secret_value().strip())


@pytest.mark.skipif(not _has_live_sarvam(), reason="Live Sarvam test requires SARVAM_API_KEY.")
def test_live_sarvam_garvit_persona_and_hinglish_tone(db_url: str) -> None:
    """Live Sarvam-105B test verifying Garvit intro + Hinglish tone matching."""
    settings = Settings(database_url=db_url)
    llm = build_llm_provider(settings)
    engine = create_db_engine(db_url)
    db = create_session_factory(engine)()
    try:
        intel_repo = IntelligenceRepository(db)
        orchestrator = AgentOrchestrator(
            repository=SessionRepository(db),
            llm_provider=llm,
            tool_registry=build_default_tool_registry(),
            classifier=IntentClassifier(llm, default_timezone=settings.default_timezone),
            contact_resolver=ContactResolver(db),
            memory_service=MemoryService(intel_repo),
            intel_repository=intel_repo,
        )
        resp = orchestrator.handle_turn(
            NormalizedInput(
                channel="whatsapp_android",
                external_user_id="+919111111111",
                message="Yaar bahut urgent hai, Simran se baat karni hai!",
            )
        )
        assert "garvit" in resp.reply.lower()
        assert "simran" in resp.reply.lower()
    finally:
        db.close()
        engine.dispose()
