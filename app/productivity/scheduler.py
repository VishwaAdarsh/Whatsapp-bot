"""Database-backed persistent scheduler with atomic job claiming, retries, backoff, and recovery."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    ProductivityPreferenceModel,
    ReminderDeliveryAttemptModel,
    ReminderModel,
    ScheduledJobModel,
)
from app.db.repository import SessionRepository
from app.logging_config import get_logger
from app.productivity.delivery import ReminderDeliveryAdapter
from app.productivity.recurrence import compute_next_occurrence_utc
from app.schemas.productivity import ReminderStatus

logger = get_logger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


class PersistentSchedulerWorker:
    """Claims and processes due ScheduledJobModel records atomically across worker restarts."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        delivery_adapter: ReminderDeliveryAdapter,
        worker_id: str | None = None,
        batch_size: int = 10,
        base_backoff_seconds: int = 30,
        stale_claim_seconds: int = 120,
        delivery_timeout_seconds: float = 15.0,
        expiry_window_seconds: int = 86400,
    ) -> None:
        self._session_factory = session_factory
        self._delivery = delivery_adapter
        self._worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self._batch_size = batch_size
        self._base_backoff = base_backoff_seconds
        self._stale_claim_seconds = stale_claim_seconds
        self._delivery_timeout = delivery_timeout_seconds
        self._expiry_window = expiry_window_seconds

    def recover_stale_jobs(self, now_utc: datetime | None = None) -> int:
        """Reset stale 'claimed' jobs back to 'pending' after a crash or server restart."""
        now = _ensure_utc(now_utc) if now_utc else _utcnow()
        cutoff = now - timedelta(seconds=self._stale_claim_seconds)
        with self._session_factory() as db:
            rows = db.scalars(
                select(ScheduledJobModel).where(
                    ScheduledJobModel.status == "claimed",
                    ScheduledJobModel.locked_at < cutoff,
                )
            ).all()
            count = 0
            for job in rows:
                job.status = "pending"
                job.locked_by = None
                job.locked_at = None
                job.updated_at = now
                count += 1
            if count:
                db.commit()
            return count

    def claim_due_jobs(self, now_utc: datetime | None = None) -> list[str]:
        """Atomically claim due pending jobs so multiple workers cannot process the same job."""
        now = _ensure_utc(now_utc) if now_utc else _utcnow()
        claimed_ids: list[str] = []

        with self._session_factory() as db:
            dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
            if dialect == "postgresql":
                stmt = (
                    select(ScheduledJobModel)
                    .where(
                        ScheduledJobModel.status == "pending",
                        ScheduledJobModel.run_at_utc <= now,
                    )
                    .order_by(ScheduledJobModel.run_at_utc.asc())
                    .limit(self._batch_size)
                    .with_for_update(skip_locked=True)
                )
                candidates = list(db.scalars(stmt).all())
                for job in candidates:
                    job.status = "claimed"
                    job.locked_by = self._worker_id
                    job.locked_at = now
                    job.updated_at = now
                    claimed_ids.append(job.id)
                db.commit()
                return claimed_ids

            # Portable atomic compare-and-set claiming for SQLite / other dialects
            candidate_ids = list(
                db.scalars(
                    select(ScheduledJobModel.id)
                    .where(
                        ScheduledJobModel.status == "pending",
                        ScheduledJobModel.run_at_utc <= now,
                    )
                    .order_by(ScheduledJobModel.run_at_utc.asc())
                    .limit(self._batch_size)
                ).all()
            )
            for jid in candidate_ids:
                res = db.execute(
                    update(ScheduledJobModel)
                    .where(
                        ScheduledJobModel.id == jid,
                        ScheduledJobModel.status == "pending",
                    )
                    .values(
                        status="claimed",
                        locked_by=self._worker_id,
                        locked_at=now,
                        updated_at=now,
                    )
                )
                if res.rowcount == 1:
                    claimed_ids.append(jid)
            db.commit()
        return claimed_ids

    def process_once(self, now_utc: datetime | None = None) -> int:
        """Recover stale jobs, claim due jobs, and execute delivery/rescheduling."""
        now = _ensure_utc(now_utc) if now_utc else _utcnow()
        self.recover_stale_jobs(now_utc=now)
        claimed_ids = self.claim_due_jobs(now_utc=now)
        processed = 0
        for job_id in claimed_ids:
            self._process_single_job(job_id, now)
            processed += 1
        return processed

    def _process_single_job(self, job_id: str, now: datetime) -> None:
        with self._session_factory() as db:
            job = db.get(ScheduledJobModel, job_id)
            if job is None:
                return
            rem = db.get(ReminderModel, job.reminder_id)
            if rem is None or rem.status in (
                ReminderStatus.CANCELLED.value,
                ReminderStatus.PAUSED.value,
            ):
                job.status = "cancelled"
                job.updated_at = now
                db.commit()
                return

            pref = db.get(ProductivityPreferenceModel, rem.user_id)
            if pref is not None and pref.agent_paused:
                job.status = "pending"
                job.locked_by = None
                job.locked_at = None
                job.updated_at = now
                db.commit()
                return

            # Check expiration for one-time reminders
            sched_utc = _ensure_utc(rem.scheduled_at_utc)
            if not rem.recurrence_rule and (now - sched_utc).total_seconds() > self._expiry_window:
                job.status = "expired"
                job.last_error = "Reminder expired past delivery window."
                job.updated_at = now
                rem.status = ReminderStatus.EXPIRED.value
                rem.delivery_status = "expired"
                rem.updated_at = now
                db.commit()
                return

            rem.status = ReminderStatus.PROCESSING.value
            rem.last_delivery_attempt_at = now
            job.attempts += 1

            outcome = self._delivery.deliver(rem, timeout_seconds=self._delivery_timeout)

            db.add(
                ReminderDeliveryAttemptModel(
                    job_id=job.id,
                    reminder_id=rem.id,
                    attempt_number=job.attempts,
                    delivery_channel=outcome.channel,
                    status=outcome.status,
                    detail=outcome.detail,
                )
            )

            if outcome.status == "delivered":
                job.status = "completed"
                job.locked_by = None
                job.locked_at = None
                job.updated_at = now
                rem.delivery_status = "delivered"
                rem.updated_at = now

                if rem.recurrence_rule:
                    next_utc = compute_next_occurrence_utc(
                        current_utc=sched_utc,
                        recurrence_rule=rem.recurrence_rule,
                        timezone_name=rem.timezone,
                    )
                    rem.scheduled_at_utc = next_utc
                    rem.next_occurrence_at_utc = next_utc
                    rem.status = ReminderStatus.SCHEDULED.value
                    next_idem = f"rem:{rem.id}:{int(next_utc.timestamp())}"
                    existing_next = db.scalars(
                        select(ScheduledJobModel).where(
                            ScheduledJobModel.idempotency_key == next_idem
                        )
                    ).first()
                    if existing_next is None:
                        db.add(
                            ScheduledJobModel(
                                user_id=rem.user_id,
                                reminder_id=rem.id,
                                job_type="reminder_delivery",
                                run_at_utc=next_utc,
                                status="pending",
                                attempts=0,
                                max_attempts=job.max_attempts,
                                idempotency_key=next_idem,
                            )
                        )
                else:
                    rem.status = ReminderStatus.DELIVERED.value

                SessionRepository(db).record_audit(
                    event_type="reminder_delivered",
                    status="success",
                    actor="worker",
                    detail_json={"reminder_id": rem.id, "job_id": job.id},
                )
                db.commit()
                return

            if outcome.status == "unsupported":
                # Honest failure: do not loop retries when channel is unsupported
                job.status = "failed"
                job.last_error = outcome.detail
                job.locked_by = None
                job.locked_at = None
                job.updated_at = now
                rem.status = ReminderStatus.FAILED.value
                rem.delivery_status = "unsupported_outbound_whatsapp"
                rem.updated_at = now
                SessionRepository(db).record_audit(
                    event_type="reminder_delivery_unsupported",
                    status="unsupported",
                    actor="worker",
                    detail_json={"reminder_id": rem.id, "job_id": job.id},
                )
                db.commit()
                return

            # Transient failure or timeout -> exponential backoff retry
            job.last_error = outcome.detail
            job.locked_by = None
            job.locked_at = None
            job.updated_at = now
            if job.attempts < job.max_attempts:
                backoff = self._base_backoff * (2 ** (job.attempts - 1))
                job.status = "pending"
                job.run_at_utc = now + timedelta(seconds=backoff)
                rem.status = ReminderStatus.SCHEDULED.value
                rem.delivery_status = f"retry_scheduled:{outcome.status}"
            else:
                job.status = "failed"
                rem.status = ReminderStatus.FAILED.value
                rem.delivery_status = f"failed:{outcome.status}"
                SessionRepository(db).record_audit(
                    event_type="reminder_delivery_failed",
                    status="failed",
                    actor="worker",
                    detail_json={"reminder_id": rem.id, "job_id": job.id, "attempts": job.attempts},
                )
            rem.updated_at = now
            db.commit()
