"""Authenticated REST API routes for tasks, reminders, and productivity preferences."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_api_token
from app.db.models import ProductivityPreferenceModel, ReminderModel, TaskModel
from app.productivity.recurrence import InvalidRecurrenceError, validate_timezone
from app.productivity.reminder_service import ReminderService, ReminderValidationError
from app.productivity.task_service import TaskService, TaskValidationError
from app.schemas.productivity import (
    ProductivityPreferenceIn,
    ProductivityPreferenceOut,
    ReminderCreateIn,
    ReminderOut,
    ReminderStatus,
    ReminderUpdateIn,
    TaskCreateIn,
    TaskOut,
    TaskPriority,
    TaskStatus,
    TaskUpdateIn,
)

productivity_router = APIRouter(dependencies=[Depends(require_api_token)])


def _task_out(t: TaskModel) -> TaskOut:
    return TaskOut(
        id=t.id,
        user_id=t.user_id,
        title=t.title,
        description=t.description,
        status=TaskStatus(t.status),
        priority=TaskPriority(t.priority),
        due_at_utc=t.due_at_utc,
        due_date_str=t.due_date_str,
        due_time_str=t.due_time_str,
        timezone=t.timezone,
        category=t.category,
        contact_id=t.contact_id,
        related_commitment=t.related_commitment,
        completed_at=t.completed_at,
        cancelled_at=t.cancelled_at,
        created_at=t.created_at,
        updated_at=t.updated_at,
    )


def _rem_out(r: ReminderModel) -> ReminderOut:
    return ReminderOut(
        id=r.id,
        user_id=r.user_id,
        task_id=r.task_id,
        title=r.title,
        scheduled_at_utc=r.scheduled_at_utc,
        timezone=r.timezone,
        recurrence_rule=r.recurrence_rule,
        status=ReminderStatus(r.status),
        next_occurrence_at_utc=r.next_occurrence_at_utc,
        last_delivery_attempt_at=r.last_delivery_attempt_at,
        delivery_status=r.delivery_status,
        created_at=r.created_at,
        updated_at=r.updated_at,
    )


# --- Tasks ---
@productivity_router.post("/api/v1/tasks", response_model=TaskOut, tags=["tasks"])
def create_task(
    payload: TaskCreateIn,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> TaskOut:
    try:
        task, _ = TaskService(db).create_task(user_id=user_id, data=payload)
        return _task_out(task)
    except (TaskValidationError, InvalidRecurrenceError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@productivity_router.get("/api/v1/tasks", response_model=list[TaskOut], tags=["tasks"])
def list_tasks(
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    task_status: TaskStatus | None = Query(default=None),
    priority: TaskPriority | None = Query(default=None),
    category: str | None = Query(default=None),
    q: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[TaskOut]:
    rows = TaskService(db).list_tasks(
        user_id=user_id, status=task_status, priority=priority, category=category, search_query=q
    )
    return [_task_out(t) for t in rows]


@productivity_router.get("/api/v1/tasks/{task_id}", response_model=TaskOut, tags=["tasks"])
def get_task(
    task_id: str,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> TaskOut:
    task = TaskService(db).get_task(user_id=user_id, task_id=task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    return _task_out(task)


@productivity_router.patch("/api/v1/tasks/{task_id}", response_model=TaskOut, tags=["tasks"])
def update_task(
    task_id: str,
    payload: TaskUpdateIn,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> TaskOut:
    try:
        task = TaskService(db).update_task(user_id=user_id, task_id=task_id, data=payload)
    except (TaskValidationError, InvalidRecurrenceError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    return _task_out(task)


@productivity_router.post("/api/v1/tasks/{task_id}/complete", response_model=TaskOut, tags=["tasks"])
def complete_task(
    task_id: str,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> TaskOut:
    task = TaskService(db).complete_task(user_id=user_id, task_id=task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    return _task_out(task)


@productivity_router.post("/api/v1/tasks/{task_id}/cancel", response_model=TaskOut, tags=["tasks"])
def cancel_task(
    task_id: str,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> TaskOut:
    task = TaskService(db).cancel_task(user_id=user_id, task_id=task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    return _task_out(task)


@productivity_router.delete("/api/v1/tasks/{task_id}", tags=["tasks"])
def delete_task(
    task_id: str,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    if not TaskService(db).delete_task(user_id=user_id, task_id=task_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    return {"task_id": task_id, "status": "deleted"}


# --- Reminders ---
@productivity_router.post("/api/v1/reminders", response_model=ReminderOut, tags=["reminders"])
def create_reminder(
    payload: ReminderCreateIn,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> ReminderOut:
    try:
        rem, _ = ReminderService(db).create_reminder(user_id=user_id, data=payload)
        return _rem_out(rem)
    except ReminderValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@productivity_router.get("/api/v1/reminders", response_model=list[ReminderOut], tags=["reminders"])
def list_reminders(
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    reminder_status: ReminderStatus | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[ReminderOut]:
    rows = ReminderService(db).list_reminders(user_id=user_id, status=reminder_status)
    return [_rem_out(r) for r in rows]


@productivity_router.patch("/api/v1/reminders/{reminder_id}", response_model=ReminderOut, tags=["reminders"])
def update_reminder(
    reminder_id: str,
    payload: ReminderUpdateIn,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> ReminderOut:
    try:
        rem = ReminderService(db).update_reminder(user_id=user_id, reminder_id=reminder_id, data=payload)
    except ReminderValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if rem is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reminder not found.")
    return _rem_out(rem)


@productivity_router.post("/api/v1/reminders/{reminder_id}/pause", response_model=ReminderOut, tags=["reminders"])
def pause_reminder(
    reminder_id: str,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> ReminderOut:
    rem = ReminderService(db).pause_reminder(user_id=user_id, reminder_id=reminder_id)
    if rem is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reminder not found.")
    return _rem_out(rem)


@productivity_router.post("/api/v1/reminders/{reminder_id}/resume", response_model=ReminderOut, tags=["reminders"])
def resume_reminder(
    reminder_id: str,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> ReminderOut:
    rem = ReminderService(db).resume_reminder(user_id=user_id, reminder_id=reminder_id)
    if rem is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reminder not found.")
    return _rem_out(rem)


@productivity_router.post("/api/v1/reminders/{reminder_id}/cancel", response_model=ReminderOut, tags=["reminders"])
def cancel_reminder(
    reminder_id: str,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> ReminderOut:
    rem = ReminderService(db).cancel_reminder(user_id=user_id, reminder_id=reminder_id)
    if rem is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reminder not found.")
    return _rem_out(rem)


@productivity_router.delete("/api/v1/reminders/{reminder_id}", tags=["reminders"])
def delete_reminder(
    reminder_id: str,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    if not ReminderService(db).delete_reminder(user_id=user_id, reminder_id=reminder_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reminder not found.")
    return {"reminder_id": reminder_id, "status": "deleted"}


# --- Preferences ---
@productivity_router.get("/api/v1/productivity/preferences", response_model=ProductivityPreferenceOut, tags=["productivity"])
def get_preferences(
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> ProductivityPreferenceOut:
    pref = db.get(ProductivityPreferenceModel, user_id)
    if pref is None:
        pref = ProductivityPreferenceModel(user_id=user_id)
        db.add(pref)
        db.commit()
        db.refresh(pref)
    return ProductivityPreferenceOut(
        user_id=pref.user_id,
        timezone=pref.timezone,
        proactive_cooldown_hours=pref.proactive_cooldown_hours,
        default_reminder_hour=pref.default_reminder_hour,
        updated_at=pref.updated_at,
    )


@productivity_router.put("/api/v1/productivity/preferences", response_model=ProductivityPreferenceOut, tags=["productivity"])
def update_preferences(
    payload: ProductivityPreferenceIn,
    user_id: str = Query(default="owner", min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> ProductivityPreferenceOut:
    try:
        validate_timezone(payload.timezone)
    except InvalidRecurrenceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    pref = db.get(ProductivityPreferenceModel, user_id)
    if pref is None:
        pref = ProductivityPreferenceModel(user_id=user_id)
        db.add(pref)
    pref.timezone = payload.timezone
    pref.proactive_cooldown_hours = payload.proactive_cooldown_hours
    pref.default_reminder_hour = payload.default_reminder_hour
    db.commit()
    db.refresh(pref)
    return ProductivityPreferenceOut(
        user_id=pref.user_id,
        timezone=pref.timezone,
        proactive_cooldown_hours=pref.proactive_cooldown_hours,
        default_reminder_hour=pref.default_reminder_hour,
        updated_at=pref.updated_at,
    )
