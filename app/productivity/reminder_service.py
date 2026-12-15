"""Reminder management service backed by atomic persistent ScheduledJobs."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ReminderModel, ScheduledJobModel
from app.db.repository import SessionRepository
from app.intelligence.memory_service import contains_sensitive_secret
from app.productivity.recurrence import (
    InvalidRecurrenceError,
    validate_recurrence_rule,
    validate_timezone,
)
from app.schemas.productivity import ReminderCreateIn, ReminderStatus, ReminderUpdateIn


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


class ReminderValidationError(ValueError):
    """Raised when a reminder or recurrence configuration is invalid."""


class ReminderService:
    """Manages one-time and recurring reminders and their persistent ScheduledJob records."""

    def __init__(self, db: Session, max_retries: int = 3) -> None:
        self._db = db
        self._max_retries = max_retries

    def create_reminder(self, user_id: str, data: ReminderCreateIn) -> tuple[ReminderModel, bool]:
        if contains_sensitive_secret(data.title):
            raise ReminderValidationError("Sensitive credentials or OTPs cannot be stored in reminders.")

        try:
            validate_timezone(data.timezone)
            rule = validate_recurrence_rule(data.recurrence_rule)
        except InvalidRecurrenceError as exc:
            raise ReminderValidationError(str(exc)) from exc

        if data.idempotency_key:
            existing = self._db.scalars(
                select(ReminderModel).where(ReminderModel.idempotency_key == data.idempotency_key)
            ).first()
            if existing is not None:
                if existing.user_id != user_id:
                    raise ReminderValidationError("Idempotency key belongs to another user.")
                return existing, False

        sched_utc = _ensure_utc(data.scheduled_at_utc)
        reminder = ReminderModel(
            user_id=user_id,
            task_id=data.task_id,
            title=data.title.strip(),
            scheduled_at_utc=sched_utc,
            timezone=data.timezone,
            recurrence_rule=rule,
            status=ReminderStatus.SCHEDULED.value,
            next_occurrence_at_utc=sched_utc,
            delivery_status="not_attempted",
            idempotency_key=data.idempotency_key,
        )
        self._db.add(reminder)
        self._db.flush()

        job_idem = f"rem:{reminder.id}:{int(sched_utc.timestamp())}"
        job = ScheduledJobModel(
            user_id=user_id,
            reminder_id=reminder.id,
            job_type="reminder_delivery",
            run_at_utc=sched_utc,
            status="pending",
            attempts=0,
            max_attempts=self._max_retries,
            idempotency_key=job_idem,
        )
        self._db.add(job)
        self._db.commit()
        self._db.refresh(reminder)

        SessionRepository(self._db).record_audit(
            event_type="reminder_scheduled",
            status="success",
            actor="productivity",
            detail_json={"user_id": user_id, "reminder_id": reminder.id, "recurrence": rule},
        )
        return reminder, True

    def get_reminder(self, user_id: str, reminder_id: str) -> ReminderModel | None:
        rem = self._db.get(ReminderModel, reminder_id)
        if rem is None or rem.user_id != user_id:
            return None
        return rem

    def list_reminders(
        self, user_id: str, status: ReminderStatus | None = None, limit: int = 50
    ) -> list[ReminderModel]:
        stmt = select(ReminderModel).where(ReminderModel.user_id == user_id)
        if status is not None:
            stmt = stmt.where(ReminderModel.status == status.value)
        stmt = stmt.order_by(ReminderModel.scheduled_at_utc.asc()).limit(limit)
        return list(self._db.scalars(stmt).all())

    def update_reminder(
        self, user_id: str, reminder_id: str, data: ReminderUpdateIn
    ) -> ReminderModel | None:
        rem = self.get_reminder(user_id, reminder_id)
        if rem is None:
            return None
        if data.title is not None:
            if contains_sensitive_secret(data.title):
                raise ReminderValidationError("Sensitive credentials or OTPs cannot be stored.")
            rem.title = data.title.strip()
        if data.timezone is not None:
            try:
                validate_timezone(data.timezone)
            except InvalidRecurrenceError as exc:
                raise ReminderValidationError(str(exc)) from exc
            rem.timezone = data.timezone
        if data.recurrence_rule is not None:
            try:
                rem.recurrence_rule = validate_recurrence_rule(data.recurrence_rule)
            except InvalidRecurrenceError as exc:
                raise ReminderValidationError(str(exc)) from exc
        if data.scheduled_at_utc is not None:
            new_sched = _ensure_utc(data.scheduled_at_utc)
            rem.scheduled_at_utc = new_sched
            rem.next_occurrence_at_utc = new_sched
            rem.status = ReminderStatus.SCHEDULED.value
            self._cancel_pending_jobs(rem.id)
            self._enqueue_job(rem, new_sched)

        rem.updated_at = _utcnow()
        self._db.commit()
        self._db.refresh(rem)
        return rem

    def pause_reminder(self, user_id: str, reminder_id: str) -> ReminderModel | None:
        rem = self.get_reminder(user_id, reminder_id)
        if rem is None:
            return None
        rem.status = ReminderStatus.PAUSED.value
        rem.updated_at = _utcnow()
        self._cancel_pending_jobs(rem.id)
        self._db.commit()
        self._db.refresh(rem)
        return rem

    def resume_reminder(self, user_id: str, reminder_id: str) -> ReminderModel | None:
        rem = self.get_reminder(user_id, reminder_id)
        if rem is None:
            return None
        target = rem.next_occurrence_at_utc or rem.scheduled_at_utc
        rem.status = ReminderStatus.SCHEDULED.value
        rem.updated_at = _utcnow()
        self._enqueue_job(rem, _ensure_utc(target))
        self._db.commit()
        self._db.refresh(rem)
        return rem

    def cancel_reminder(self, user_id: str, reminder_id: str) -> ReminderModel | None:
        rem = self.get_reminder(user_id, reminder_id)
        if rem is None:
            return None
        rem.status = ReminderStatus.CANCELLED.value
        rem.updated_at = _utcnow()
        self._cancel_pending_jobs(rem.id)
        self._db.commit()
        self._db.refresh(rem)
        SessionRepository(self._db).record_audit(
            event_type="reminder_cancelled",
            status="success",
            actor="productivity",
            detail_json={"user_id": user_id, "reminder_id": rem.id},
        )
        return rem

    def delete_reminder(self, user_id: str, reminder_id: str) -> bool:
        rem = self.get_reminder(user_id, reminder_id)
        if rem is None:
            return False
        self._db.delete(rem)
        self._db.commit()
        return True

    def _cancel_pending_jobs(self, reminder_id: str) -> None:
        jobs = self._db.scalars(
            select(ScheduledJobModel).where(
                ScheduledJobModel.reminder_id == reminder_id,
                ScheduledJobModel.status == "pending",
            )
        ).all()
        now = _utcnow()
        for j in jobs:
            j.status = "cancelled"
            j.updated_at = now

    def _enqueue_job(self, rem: ReminderModel, run_at_utc: datetime) -> None:
        job_idem = f"rem:{rem.id}:{int(run_at_utc.timestamp())}:{int(_utcnow().timestamp() * 1000)}"
        self._db.add(
            ScheduledJobModel(
                user_id=rem.user_id,
                reminder_id=rem.id,
                job_type="reminder_delivery",
                run_at_utc=run_at_utc,
                status="pending",
                attempts=0,
                max_attempts=self._max_retries,
                idempotency_key=job_idem,
            )
        )
