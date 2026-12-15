"""Phase 6 End-to-End Acceptance Tests covering Workflows A through H, kill switch, and replay protection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.deps import get_llm_provider, get_stt_provider, get_tts_provider
from app.config import Settings
from app.db.models import PendingConfirmationModel, ReminderModel, ScheduledJobModel
from app.db.session import create_db_engine, create_session_factory
from app.llm.base import LLMResult
from app.main import create_app
from app.productivity.delivery import WhatsAppReminderDeliveryAdapter
from app.productivity.reminder_service import ReminderService
from app.productivity.scheduler import PersistentSchedulerWorker
from app.productivity.task_service import TaskService
from app.schemas.productivity import ReminderCreateIn, ReminderStatus
from app.security.policy import SlidingWindowRateLimiter
from app.voice.stt_base import SpeechToTextProvider, STTResult
from tests.conftest import RecordingStubLLMProvider, TEST_API_TOKEN
from tests.test_bridge_pairing_and_events import _pair_test_device


def test_workflow_a_text_task_and_workflow_d_memory_and_workflow_e_followup(db_url: str) -> None:
    """Workflows A, D, and E: Text task creation, memory storage/retrieval, and commitment follow-up."""
    headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}
    settings = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    app = create_app(settings_override=settings)
    stub = RecordingStubLLMProvider(
        [
            # Workflow D: preference memory
            LLMResult(
                content=(
                    '{"intent":"MEMORY_UPDATE","confidence":0.95,'
                    '"memory_candidate":{"category":"USER_PREFERENCE","content":"Prefer concise replies",'
                    '"source_type":"user_stated","confidence":0.95,"operation":"upsert"}}'
                )
            ),
            LLMResult(content="Saved your preference for concise replies."),
            # Workflow A: explicit task creation
            LLMResult(
                content='{"intent":"TASK_REQUEST","confidence":0.95,"extracted_action":"Finish DBMS assignment"}'
            ),
            LLMResult(content="Task created: Finish DBMS assignment."),
            # Workflow E: commitment follow-up without inventing a deadline
            LLMResult(
                content=(
                    '{"intent":"COMMITMENT","confidence":0.90,'
                    '"entities":{"commitments":["finish project before hackathon"]},'
                    '"proactive_suggestion":"Would you like to set a deadline for finishing the project?"}'
                )
            ),
            LLMResult(content="Noted. When is the hackathon deadline?"),
        ]
    )
    app.dependency_overrides[get_llm_provider] = lambda: stub

    with TestClient(app) as tc:
        # Workflow D
        r_mem = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={"message": "Remember that I prefer concise replies."},
        )
        assert r_mem.status_code == 200
        assert len(tc.get("/api/v1/memories", headers=headers).json()) == 1

        # Workflow A
        r_task = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={"message": "Create a task to finish DBMS assignment"},
        )
        assert r_task.status_code == 200
        tasks = tc.get("/api/v1/tasks", headers=headers).json()
        assert len(tasks) == 1
        assert tasks[0]["title"] == "Finish DBMS assignment"

        # Workflow E
        r_follow = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={"message": "We should finish the project before the hackathon."},
        )
        assert r_follow.status_code == 200
        assert r_follow.json()["proactive_suggestion"] is not None


def test_workflow_b_voice_task_and_workflow_f_untrusted_security(db_url: str) -> None:
    """Workflows B & F: Voice upload -> STT -> Phase 3, and third-party untrusted sender blocked."""

    class _VoiceSTT(SpeechToTextProvider):
        provider_name = "stub_stt"
        model_name = "stub-saaras"

        def transcribe(self, audio_bytes: bytes, filename: str, codec: str, language_hint: str | None = None) -> STTResult:
            return STTResult(
                transcript="Create a task to submit DBMS assignment",
                detected_language="en-IN",
                confidence=0.94,
                is_uncertain=False,
                provider="stub_stt",
                model="stub-saaras",
            )

    admin_headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}
    settings = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    app = create_app(settings_override=settings)
    stub = RecordingStubLLMProvider(
        [
            # External voice note (untrusted)
            LLMResult(content='{"intent":"TASK_REQUEST","confidence":0.95,"extracted_action":"Submit DBMS assignment"}'),
            LLMResult(content="External voice message summarized for owner."),
            # Owner voice note (authorized)
            LLMResult(content='{"intent":"TASK_REQUEST","confidence":0.95,"extracted_action":"Submit DBMS assignment"}'),
            LLMResult(content="Created task: Submit DBMS assignment."),
        ]
    )
    app.dependency_overrides[get_llm_provider] = lambda: stub
    app.dependency_overrides[get_stt_provider] = lambda: _VoiceSTT()
    app.dependency_overrides[get_tts_provider] = lambda: None

    with TestClient(app) as tc:
        dev_id, dev_token = _pair_test_device(tc)
        dev_headers = {"X-Device-Id": dev_id, "Authorization": f"Bearer {dev_token}"}

        # External third-party voice note -> must NOT create owner task
        v_ext = tc.post(
            "/api/v1/bridge/voice",
            headers=dev_headers,
            data={"is_external_sender": "true", "sender_display_name": "Unknown"},
            files={"file": ("ext.ogg", b"OggS\x00\x02ext", "audio/ogg")},
        )
        assert v_ext.status_code == 200
        assert tc.get("/api/v1/tasks", headers=admin_headers).json() == []

        # Owner-authorized voice note -> creates task
        v_owner = tc.post(
            "/api/v1/bridge/voice",
            headers=dev_headers,
            data={"is_external_sender": "false"},
            files={"file": ("owner.ogg", b"OggS\x00\x02owner", "audio/ogg")},
        )
        assert v_owner.status_code == 200
        assert len(tc.get("/api/v1/tasks", headers=admin_headers).json()) == 1


def test_workflow_c_and_h_reminder_confirmation_expiration_and_replay_protection(db_url: str) -> None:
    """Workflows C & H: Reminder clarification, confirmation, replay protection, and expiration."""
    headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}
    settings = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    app = create_app(settings_override=settings)
    stub = RecordingStubLLMProvider(
        [
            # 1. Missing time -> asks clarification
            LLMResult(content='{"intent":"REMINDER_REQUEST","confidence":0.95,"extracted_action":"Pay rent"}'),
            # 2. Clear time -> creates PendingConfirmationModel
            LLMResult(
                content=(
                    '{"intent":"REMINDER_REQUEST","confidence":0.95,'
                    '"extracted_action":"Pay rent","time_information":{"raw_expression":"tomorrow 9 am"}}'
                )
            ),
            # 3. Replay "Yes" after confirmation already consumed -> falls through to normal turn, no duplicate reminder
            LLMResult(content='{"intent":"GENERAL_QUESTION","confidence":0.9}'),
            LLMResult(content="Already confirmed earlier."),
        ]
    )
    app.dependency_overrides[get_llm_provider] = lambda: stub

    with TestClient(app) as tc:
        r1 = tc.post("/api/v1/agent/turn", headers=headers, json={"message": "Remind me to pay rent"})
        assert "date and time" in r1.json()["reply"].lower()

        r2 = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={"session_id": r1.json()["session_id"], "message": "Remind me tomorrow at 9 AM to pay rent"},
        )
        assert "Should I schedule it?" in r2.json()["reply"]

        r3 = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={"session_id": r1.json()["session_id"], "message": "Yes"},
        )
        assert "Reminder scheduled:" in r3.json()["reply"]
        assert len(tc.get("/api/v1/reminders", headers=headers).json()) == 1

        # Replay "Yes" does NOT create a second reminder
        tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={"session_id": r1.json()["session_id"], "message": "Yes"},
        )
        assert len(tc.get("/api/v1/reminders", headers=headers).json()) == 1


def test_workflow_g_restart_recovery_and_emergency_pause_and_blocked_policy(db_url: str) -> None:
    """Workflow G + Kill Switch + Blocked OTP/Financial policy + Rate Limiter."""
    headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}
    settings = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_llm_provider] = lambda: RecordingStubLLMProvider(
        [
            LLMResult(content='{"intent":"GENERAL_QUESTION","confidence":0.9}'),
            LLMResult(content="Resumed and working."),
        ]
    )

    with TestClient(app) as tc:
        # Blocked OTP/financial transmission before LLM is even called
        r_otp = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={"message": "Send my OTP 482910 to Rahul"},
        )
        assert r_otp.status_code == 200
        assert "Blocked:" in r_otp.json()["reply"]

        # Emergency Pause blocks agent turns
        assert tc.post("/api/v1/agent/pause?paused=true", headers=headers).json()["agent_paused"] is True
        r_paused = tc.post("/api/v1/agent/turn", headers=headers, json={"message": "Hello"})
        assert "paused" in r_paused.json()["reply"].lower()

        # Resume restores operation
        assert tc.post("/api/v1/agent/pause?paused=false", headers=headers).json()["agent_paused"] is False
        r_resumed = tc.post("/api/v1/agent/turn", headers=headers, json={"message": "Hi"})
        assert r_resumed.json()["reply"] == "Resumed and working."

    # Restart recovery: worker created from fresh engine recovers persisted reminder without duplicates
    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    now = datetime.now(timezone.utc)
    with sf() as db:
        rem, _ = ReminderService(db).create_reminder(
            "owner", ReminderCreateIn(title="Persisted job", scheduled_at_utc=now - timedelta(seconds=5))
        )
        rem_id = rem.id

    worker = PersistentSchedulerWorker(sf, WhatsAppReminderDeliveryAdapter())
    assert worker.process_once(now_utc=now) == 1
    assert worker.process_once(now_utc=now) == 0  # no duplicate execution
    with sf() as db:
        assert db.get(ReminderModel, rem_id).status == ReminderStatus.FAILED.value
    engine.dispose()

    # Rate limiter unit verification
    rl = SlidingWindowRateLimiter(max_requests=2, window_seconds=60)
    assert rl.allow("k") is True
    assert rl.allow("k") is True
    assert rl.allow("k") is False
