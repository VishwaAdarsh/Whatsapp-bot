"""Task management service with user isolation, idempotency, overdue detection, and audit logging."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import TaskModel
from app.db.repository import SessionRepository
from app.intelligence.memory_service import contains_sensitive_secret
from app.productivity.recurrence import validate_timezone
from app.schemas.productivity import TaskCreateIn, TaskPriority, TaskStatus, TaskUpdateIn


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


class TaskValidationError(ValueError):
    """Raised when a task operation violates validation or security rules."""


class TaskService:
    """Authoritative CRUD, filtering, overdue detection, and search over personal tasks."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def create_task(self, user_id: str, data: TaskCreateIn) -> tuple[TaskModel, bool]:
        """Create a task idempotently. Returns (task, created_new)."""
        if contains_sensitive_secret(data.title) or (
            data.description and contains_sensitive_secret(data.description)
        ):
            raise TaskValidationError("Sensitive credentials or OTPs cannot be stored in tasks.")

        validate_timezone(data.timezone)

        if data.idempotency_key:
            existing = self._db.scalars(
                select(TaskModel).where(TaskModel.idempotency_key == data.idempotency_key)
            ).first()
            if existing is not None:
                if existing.user_id != user_id:
                    raise TaskValidationError("Idempotency key belongs to another user.")
                return existing, False

        due_utc = _ensure_utc(data.due_at_utc) if data.due_at_utc else None
        due_date_str = data.due_date_str
        due_time_str = data.due_time_str
        if due_utc is not None and not due_date_str:
            local_dt = due_utc.astimezone(ZoneInfo(data.timezone))
            due_date_str = local_dt.strftime("%Y-%m-%d")
            due_time_str = due_time_str or local_dt.strftime("%H:%M")

        task = TaskModel(
            user_id=user_id,
            title=data.title.strip(),
            description=data.description.strip() if data.description else None,
            status=TaskStatus.PENDING.value,
            priority=data.priority.value,
            due_at_utc=due_utc,
            due_date_str=due_date_str,
            due_time_str=due_time_str,
            timezone=data.timezone,
            category=data.category.strip() if data.category else None,
            contact_id=data.contact_id,
            related_commitment=data.related_commitment,
            idempotency_key=data.idempotency_key,
        )
        self._db.add(task)
        self._db.commit()
        self._db.refresh(task)
        SessionRepository(self._db).record_audit(
            event_type="task_created",
            status="success",
            actor="productivity",
            detail_json={"user_id": user_id, "task_id": task.id, "priority": task.priority},
        )
        return task, True

    def get_task(self, user_id: str, task_id: str) -> TaskModel | None:
        task = self._db.get(TaskModel, task_id)
        if task is None or task.user_id != user_id:
            return None
        return task

    def list_tasks(
        self,
        user_id: str,
        status: TaskStatus | None = None,
        priority: TaskPriority | None = None,
        category: str | None = None,
        due_date_str: str | None = None,
        search_query: str | None = None,
        limit: int = 50,
    ) -> list[TaskModel]:
        stmt = select(TaskModel).where(TaskModel.user_id == user_id)
        if status is not None:
            stmt = stmt.where(TaskModel.status == status.value)
        if priority is not None:
            stmt = stmt.where(TaskModel.priority == priority.value)
        if category is not None:
            stmt = stmt.where(TaskModel.category == category)
        if due_date_str is not None:
            stmt = stmt.where(TaskModel.due_date_str == due_date_str)
        stmt = stmt.order_by(TaskModel.created_at.desc()).limit(limit)
        rows = list(self._db.scalars(stmt).all())

        if search_query and search_query.strip():
            q = search_query.strip().lower()
            rows = [
                t
                for t in rows
                if q in t.title.lower() or (t.description and q in t.description.lower())
            ]
        return rows

    def list_today_tasks(self, user_id: str, timezone_name: str = "Asia/Kolkata") -> list[TaskModel]:
        tz = validate_timezone(timezone_name)
        today_str = _utcnow().astimezone(tz).strftime("%Y-%m-%d")
        rows = self.list_tasks(user_id=user_id, due_date_str=today_str)
        return [t for t in rows if t.status in (TaskStatus.PENDING.value, TaskStatus.IN_PROGRESS.value)]

    def list_upcoming_tasks(self, user_id: str, days: int = 7) -> list[TaskModel]:
        now = _utcnow()
        end = now + timedelta(days=days)
        rows = self.list_tasks(user_id=user_id, limit=100)
        return [
            t
            for t in rows
            if t.status in (TaskStatus.PENDING.value, TaskStatus.IN_PROGRESS.value)
            and t.due_at_utc is not None
            and now <= _ensure_utc(t.due_at_utc) <= end
        ]

    def list_overdue_tasks(
        self,
        user_id: str,
        reference_utc: datetime | None = None,
        respect_cooldown_hours: int | None = None,
    ) -> list[TaskModel]:
        now = _ensure_utc(reference_utc) if reference_utc else _utcnow()
        rows = self.list_tasks(user_id=user_id, limit=100)
        overdue: list[TaskModel] = []
        for t in rows:
            if t.status not in (TaskStatus.PENDING.value, TaskStatus.IN_PROGRESS.value):
                continue
            if t.due_at_utc is None or _ensure_utc(t.due_at_utc) >= now:
                continue
            if respect_cooldown_hours is not None and t.last_reminded_overdue_at is not None:
                cooldown_until = _ensure_utc(t.last_reminded_overdue_at) + timedelta(
                    hours=respect_cooldown_hours
                )
                if now < cooldown_until:
                    continue
            overdue.append(t)
        return overdue

    def mark_overdue_notified(self, tasks: list[TaskModel]) -> None:
        if not tasks:
            return
        now = _utcnow()
        for t in tasks:
            t.last_reminded_overdue_at = now
        self._db.commit()

    def update_task(self, user_id: str, task_id: str, data: TaskUpdateIn) -> TaskModel | None:
        task = self.get_task(user_id, task_id)
        if task is None:
            return None
        if data.title is not None:
            if contains_sensitive_secret(data.title):
                raise TaskValidationError("Sensitive credentials or OTPs cannot be stored.")
            task.title = data.title.strip()
        if data.description is not None:
            if contains_sensitive_secret(data.description):
                raise TaskValidationError("Sensitive credentials or OTPs cannot be stored.")
            task.description = data.description.strip()
        if data.status is not None:
            task.status = data.status.value
            if data.status == TaskStatus.COMPLETED:
                task.completed_at = _utcnow()
            elif data.status == TaskStatus.CANCELLED:
                task.cancelled_at = _utcnow()
        if data.priority is not None:
            task.priority = data.priority.value
        if data.timezone is not None:
            validate_timezone(data.timezone)
            task.timezone = data.timezone
        if data.due_at_utc is not None:
            due_utc = _ensure_utc(data.due_at_utc)
            task.due_at_utc = due_utc
            local_dt = due_utc.astimezone(ZoneInfo(task.timezone))
            task.due_date_str = local_dt.strftime("%Y-%m-%d")
            task.due_time_str = local_dt.strftime("%H:%M")
        if data.due_date_str is not None:
            task.due_date_str = data.due_date_str
        if data.due_time_str is not None:
            task.due_time_str = data.due_time_str
        if data.category is not None:
            task.category = data.category.strip()
        task.updated_at = _utcnow()
        self._db.commit()
        self._db.refresh(task)
        return task

    def complete_task(self, user_id: str, task_id: str) -> TaskModel | None:
        task = self.get_task(user_id, task_id)
        if task is None:
            return None
        task.status = TaskStatus.COMPLETED.value
        task.completed_at = _utcnow()
        task.updated_at = _utcnow()
        self._db.commit()
        self._db.refresh(task)
        SessionRepository(self._db).record_audit(
            event_type="task_completed",
            status="success",
            actor="productivity",
            detail_json={"user_id": user_id, "task_id": task.id},
        )
        return task

    def cancel_task(self, user_id: str, task_id: str) -> TaskModel | None:
        task = self.get_task(user_id, task_id)
        if task is None:
            return None
        task.status = TaskStatus.CANCELLED.value
        task.cancelled_at = _utcnow()
        task.updated_at = _utcnow()
        self._db.commit()
        self._db.refresh(task)
        SessionRepository(self._db).record_audit(
            event_type="task_cancelled",
            status="success",
            actor="productivity",
            detail_json={"user_id": user_id, "task_id": task.id},
        )
        return task

    def delete_task(self, user_id: str, task_id: str) -> bool:
        task = self.get_task(user_id, task_id)
        if task is None:
            return False
        self._db.delete(task)
        self._db.commit()
        SessionRepository(self._db).record_audit(
            event_type="task_deleted",
            status="success",
            actor="productivity",
            detail_json={"user_id": user_id, "task_id": task_id},
        )
        return True
