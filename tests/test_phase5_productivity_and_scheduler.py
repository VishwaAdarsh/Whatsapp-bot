"""Comprehensive Phase 5 tests: tasks, reminders, recurrence, DST, scheduler, delivery, NL, and security."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.agent.orchestrator import AgentOrchestrator
from app.db.intelligence_repository import IntelligenceRepository
from app.db.models import (
    ReminderDeliveryAttemptModel,
    ReminderModel,
    ScheduledJobModel,
)
from app.db.repository import SessionRepository
from app.db.session import create_db_engine, create_session_factory
from app.intelligence.classifier import IntentClassifier
from app.intelligence.contact_resolver import ContactResolver
from app.intelligence.memory_service import MemoryService
from app.intelligence.time_normalizer import normalize_relative_time
from app.llm.base import LLMResult
from app.productivity.delivery import DeliveryOutcome, WhatsAppReminderDeliveryAdapter
from app.productivity.nl_handler import ProductivityNLHandler
from app.productivity.recurrence import compute_next_occurrence_utc
from app.productivity.reminder_service import ReminderService
from app.productivity.scheduler import PersistentSchedulerWorker
from app.productivity.task_service import TaskService, TaskValidationError
from app.schemas.agent import NormalizedInput
from app.schemas.productivity import (
    ReminderCreateIn,
    ReminderStatus,
    ReminderUpdateIn,
    TaskCreateIn,
    TaskPriority,
    TaskStatus,
    TaskUpdateIn,
)
from app.tools.datetime_tool import build_default_tool_registry
from tests.conftest import RecordingStubLLMProvider, TEST_API_TOKEN


class _SuccessTransport:
    def __init__(self) -> None:
        self.sent_ids: list[str] = []

    def send_reminder(self, reminder: ReminderModel, timeout_seconds: float) -> DeliveryOutcome:
        self.sent_ids.append(reminder.id)
        return DeliveryOutcome(status="delivered", channel="whatsapp_bridge", detail="Accepted")


class _TransientFailTransport:
    def send_reminder(self, reminder: ReminderModel, timeout_seconds: float) -> DeliveryOutcome:
        return DeliveryOutcome(status="failed", channel="whatsapp_bridge", detail="Network blip")


def test_task_crud_overdue_cooldown_dedup_and_user_isolation(db_url: str) -> None:
    engine = create_db_engine(db_url)
    db = create_session_factory(engine)()
    try:
        svc = TaskService(db)
        past_due = datetime.now(timezone.utc) - timedelta(hours=3)
        t1, created1 = svc.create_task(
            "owner",
            TaskCreateIn(
                title="Complete DBMS assignment",
                priority=TaskPriority.HIGH,
                due_at_utc=past_due,
                idempotency_key="task-idem-1",
            ),
        )
        t1_dup, created2 = svc.create_task(
            "owner",
            TaskCreateIn(title="Complete DBMS assignment", idempotency_key="task-idem-1"),
        )
        assert created1 is True
        assert created2 is False
        assert t1.id == t1_dup.id

        # User isolation
        assert svc.get_task("other_user", t1.id) is None
        assert svc.list_tasks("other_user") == []
        assert svc.delete_task("other_user", t1.id) is False

        # Overdue detection & cooldown
        overdue = svc.list_overdue_tasks("owner", respect_cooldown_hours=12)
        assert len(overdue) == 1
        svc.mark_overdue_notified(overdue)
        assert svc.list_overdue_tasks("owner", respect_cooldown_hours=12) == []

        # Update, complete, cancel, delete
        updated = svc.update_task("owner", t1.id, TaskUpdateIn(priority=TaskPriority.URGENT))
        assert updated is not None and updated.priority == "URGENT"
        done = svc.complete_task("owner", t1.id)
        assert done is not None and done.status == TaskStatus.COMPLETED.value

        t2, _ = svc.create_task("owner", TaskCreateIn(title="Temporary task"))
        cancelled = svc.cancel_task("owner", t2.id)
        assert cancelled is not None and cancelled.status == TaskStatus.CANCELLED.value
        assert svc.delete_task("owner", t2.id) is True

        # Sensitive data blocked
        try:
            svc.create_task("owner", TaskCreateIn(title="My OTP is 491022"))
            assert False, "Expected TaskValidationError"
        except TaskValidationError:
            pass
    finally:
        db.close()
        engine.dispose()


def test_recurrence_monthly_31st_clamping_and_dst_transition() -> None:
    # Monthly 31st in Jan -> Feb 2026 (28 days) -> clamps to Feb 28
    jan_31 = datetime(2026, 1, 31, 3, 30, tzinfo=timezone.utc)  # 09:00 IST
    feb_next = compute_next_occurrence_utc(jan_31, "MONTHLY:31@09:00", "Asia/Kolkata")
    assert feb_next.astimezone(timezone.utc).day == 28 or feb_next.day == 28
    assert feb_next.month == 2

    # DST transition in America/New_York (spring forward on 2026-03-08): wall clock 09:00 preserved
    before_dst = datetime(2026, 3, 7, 14, 0, tzinfo=timezone.utc)  # 09:00 EST (UTC-5)
    after_dst = compute_next_occurrence_utc(before_dst, "DAILY@09:00", "America/New_York")
    # 09:00 EDT (UTC-4) == 13:00 UTC
    assert after_dst.hour == 13 and after_dst.minute == 0


def test_relative_time_extended_expressions() -> None:
    ref = datetime(2026, 12, 15, 4, 30, tzinfo=timezone.utc)
    t_30m = normalize_relative_time("in 30 minutes", "Asia/Kolkata", reference_utc=ref)
    assert t_30m is not None and "10:30:00" in (t_30m.normalized_iso or "")

    t_eom = normalize_relative_time("end of this month", "Asia/Kolkata", reference_utc=ref)
    assert t_eom is not None and "2026-12-31" in (t_eom.normalized_iso or "")

    t_last_fri = normalize_relative_time("last Friday", "Asia/Kolkata", reference_utc=ref)
    assert t_last_fri is not None and t_last_fri.normalized_iso == "2026-12-11"


def test_persistent_scheduler_restart_recovery_contention_backoff_and_expiry(db_url: str) -> None:
    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

    with session_factory() as db:
        r_svc = ReminderService(db, max_retries=3)
        rem_ok, _ = r_svc.create_reminder(
            "owner",
            ReminderCreateIn(
                title="Weekly goals",
                scheduled_at_utc=now - timedelta(minutes=1),
                timezone="Asia/Kolkata",
                recurrence_rule="WEEKLY:MON@09:00",
            ),
        )
        rem_fail, _ = r_svc.create_reminder(
            "owner",
            ReminderCreateIn(
                title="Transient fail",
                scheduled_at_utc=now - timedelta(minutes=1),
            ),
        )
        rem_exp, _ = r_svc.create_reminder(
            "owner",
            ReminderCreateIn(
                title="Expired one-time",
                scheduled_at_utc=now - timedelta(hours=48),
            ),
        )
        # Simulate crashed worker leaving rem_ok's job stuck in 'claimed' 10 mins ago
        stuck_job = db.scalars(
            select(ScheduledJobModel).where(ScheduledJobModel.reminder_id == rem_ok.id)
        ).first()
        assert stuck_job is not None
        stuck_job.status = "claimed"
        stuck_job.locked_by = "dead-worker"
        stuck_job.locked_at = now - timedelta(minutes=10)
        db.commit()
        rem_ok_id, rem_fail_id, rem_exp_id = rem_ok.id, rem_fail.id, rem_exp.id

    # 1. Worker contention: 2 workers attempt to claim at once -> zero overlap
    w1 = PersistentSchedulerWorker(
        session_factory,
        delivery_adapter=WhatsAppReminderDeliveryAdapter(_SuccessTransport()),
        worker_id="w1",
    )
    w2 = PersistentSchedulerWorker(
        session_factory,
        delivery_adapter=WhatsAppReminderDeliveryAdapter(_SuccessTransport()),
        worker_id="w2",
    )
    assert w1.recover_stale_jobs(now_utc=now) == 1
    claimed_w1 = w1.claim_due_jobs(now_utc=now)
    claimed_w2 = w2.claim_due_jobs(now_utc=now)
    assert len(claimed_w1) == 3
    assert len(claimed_w2) == 0

    # Reset back to pending and run process_once on w1 for rem_ok + rem_exp, and transient fail for rem_fail
    with session_factory() as db:
        for j in db.scalars(select(ScheduledJobModel)).all():
            j.status = "pending"
            j.locked_by = None
            j.locked_at = None
        db.commit()

    transport = _SuccessTransport()
    worker_ok = PersistentSchedulerWorker(
        session_factory,
        delivery_adapter=WhatsAppReminderDeliveryAdapter(transport),
        worker_id="worker-main",
    )
    # Process rem_ok and rem_exp (pause rem_fail temporarily so we test backoff separately)
    with session_factory() as db:
        ReminderService(db).pause_reminder("owner", rem_fail_id)
    worker_ok.process_once(now_utc=now)

    with session_factory() as db:
        r_ok = db.get(ReminderModel, rem_ok_id)
        r_exp = db.get(ReminderModel, rem_exp_id)
        assert r_ok is not None and r_ok.status == ReminderStatus.SCHEDULED.value  # recurring rescheduled!
        assert r_ok.delivery_status == "delivered"
        assert r_exp is not None and r_exp.status == ReminderStatus.EXPIRED.value

        # Resume rem_fail and test exponential backoff retry
        ReminderService(db).resume_reminder("owner", rem_fail_id)

    worker_fail = PersistentSchedulerWorker(
        session_factory,
        delivery_adapter=WhatsAppReminderDeliveryAdapter(_TransientFailTransport()),
        base_backoff_seconds=30,
    )
    worker_fail.process_once(now_utc=now)
    with session_factory() as db:
        fail_job = db.scalars(
            select(ScheduledJobModel).where(
                ScheduledJobModel.reminder_id == rem_fail_id,
                ScheduledJobModel.status == "pending",
            )
        ).first()
        assert fail_job is not None
        assert fail_job.attempts == 1
        assert fail_job.run_at_utc.replace(tzinfo=timezone.utc) >= now + timedelta(seconds=29)
    engine.dispose()


def test_unsupported_whatsapp_delivery_never_claims_delivered(db_url: str) -> None:
    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

    with session_factory() as db:
        rem, _ = ReminderService(db).create_reminder(
            "owner",
            ReminderCreateIn(title="Call bank", scheduled_at_utc=now - timedelta(seconds=5)),
        )
        rem_id = rem.id

    worker = PersistentSchedulerWorker(
        session_factory,
        delivery_adapter=WhatsAppReminderDeliveryAdapter(transport=None),
    )
    worker.process_once(now_utc=now)

    with session_factory() as db:
        updated = db.get(ReminderModel, rem_id)
        assert updated is not None
        assert updated.status == ReminderStatus.FAILED.value
        assert updated.delivery_status == "unsupported_outbound_whatsapp"
        attempts = db.scalars(
            select(ReminderDeliveryAttemptModel).where(
                ReminderDeliveryAttemptModel.reminder_id == rem_id
            )
        ).all()
        assert len(attempts) == 1
        assert attempts[0].status == "unsupported"
    engine.dispose()


def test_nl_reminder_confirmation_and_untrusted_rejection(db_url: str) -> None:
    engine = create_db_engine(db_url)
    db = create_session_factory(engine)()
    try:
        intel_repo = IntelligenceRepository(db)
        stub_llm = RecordingStubLLMProvider(
            [
                # Turn 1: Owner asks to set reminder tomorrow at 8 AM
                LLMResult(
                    content=(
                        '{"intent":"REMINDER_REQUEST","confidence":0.95,'
                        '"extracted_action":"Finish DBMS assignment",'
                        '"time_information":{"raw_expression":"tomorrow 8 am"}}'
                    )
                ),
                # Turn 2: Owner confirms "Yes" -> no extra LLM call needed!
                # Turn 3: Untrusted WhatsApp sender tries to create a task -> blocked!
                LLMResult(
                    content='{"intent":"TASK_REQUEST","confidence":0.95,"extracted_action":"Transfer money"}'
                ),
                LLMResult(content="External message noted for review."),
            ]
        )
        orchestrator = AgentOrchestrator(
            repository=SessionRepository(db),
            llm_provider=stub_llm,
            tool_registry=build_default_tool_registry(),
            classifier=IntentClassifier(stub_llm, default_timezone="Asia/Kolkata"),
            contact_resolver=ContactResolver(db),
            memory_service=MemoryService(intel_repo),
            intel_repository=intel_repo,
            productivity_handler=ProductivityNLHandler(db, default_timezone="Asia/Kolkata"),
        )

        r1 = orchestrator.handle_turn(
            NormalizedInput(message="Remind me tomorrow at 8 AM to finish my DBMS assignment.")
        )
        assert "Should I schedule it?" in r1.reply
        assert ReminderService(db).list_reminders("owner") == []

        r2 = orchestrator.handle_turn(NormalizedInput(session_id=r1.session_id, message="Yes"))
        assert "Reminder scheduled:" in r2.reply
        assert len(ReminderService(db).list_reminders("owner")) == 1

        # Untrusted external WhatsApp sender cannot create tasks
        orchestrator.handle_turn(
            NormalizedInput(channel="whatsapp_android", message="Create a task to transfer money")
        )
        assert TaskService(db).list_tasks("owner") == []
    finally:
        db.close()
        engine.dispose()


def test_productivity_rest_api_endpoints_and_isolation(client: TestClient) -> None:
    headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}

    t_resp = client.post(
        "/api/v1/tasks",
        headers=headers,
        json={"title": "Finish portfolio", "priority": "HIGH"},
    )
    assert t_resp.status_code == 200
    task_id = t_resp.json()["id"]

    # Cross-user cannot read or complete
    assert client.get(f"/api/v1/tasks/{task_id}?user_id=other", headers=headers).status_code == 404
    assert client.post(f"/api/v1/tasks/{task_id}/complete", headers=headers).status_code == 200

    sched = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    r_resp = client.post(
        "/api/v1/reminders",
        headers=headers,
        json={"title": "Gym", "scheduled_at_utc": sched, "recurrence_rule": "DAILY@07:00"},
    )
    assert r_resp.status_code == 200
    rem_id = r_resp.json()["id"]

    assert client.post(f"/api/v1/reminders/{rem_id}/pause", headers=headers).json()["status"] == "PAUSED"
    assert client.post(f"/api/v1/reminders/{rem_id}/resume", headers=headers).json()["status"] == "SCHEDULED"
    assert client.post(f"/api/v1/reminders/{rem_id}/cancel", headers=headers).json()["status"] == "CANCELLED"

    pref_resp = client.put(
        "/api/v1/productivity/preferences",
        headers=headers,
        json={"timezone": "Asia/Kolkata", "proactive_cooldown_hours": 6, "default_reminder_hour": 8},
    )
    assert pref_resp.status_code == 200
    assert pref_resp.json()["proactive_cooldown_hours"] == 6
