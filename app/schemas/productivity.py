"""Pydantic schemas for Phase 5 tasks, reminders, and productivity preferences."""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class TaskStatus(str, Enum):
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    ARCHIVED = "ARCHIVED"


class TaskPriority(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    URGENT = "URGENT"


class ReminderStatus(str, Enum):
    PENDING = "PENDING"
    SCHEDULED = "SCHEDULED"
    PROCESSING = "PROCESSING"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    PAUSED = "PAUSED"


class TaskCreateIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    priority: TaskPriority = TaskPriority.MEDIUM
    due_at_utc: datetime | None = None
    due_date_str: str | None = Field(default=None, max_length=10)
    due_time_str: str | None = Field(default=None, max_length=8)
    timezone: str = Field(default="Asia/Kolkata", max_length=64)
    category: str | None = Field(default=None, max_length=64)
    contact_id: str | None = Field(default=None, max_length=36)
    related_commitment: str | None = Field(default=None, max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=192)


class TaskUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    due_at_utc: datetime | None = None
    due_date_str: str | None = Field(default=None, max_length=10)
    due_time_str: str | None = Field(default=None, max_length=8)
    timezone: str | None = Field(default=None, max_length=64)
    category: str | None = Field(default=None, max_length=64)


class TaskOut(BaseModel):
    id: str
    user_id: str
    title: str
    description: str | None
    status: TaskStatus
    priority: TaskPriority
    due_at_utc: datetime | None
    due_date_str: str | None
    due_time_str: str | None
    timezone: str
    category: str | None
    contact_id: str | None
    related_commitment: str | None
    completed_at: datetime | None
    cancelled_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ReminderCreateIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    scheduled_at_utc: datetime
    timezone: str = Field(default="Asia/Kolkata", max_length=64)
    recurrence_rule: str | None = Field(default=None, max_length=64)
    task_id: str | None = Field(default=None, max_length=36)
    idempotency_key: str | None = Field(default=None, max_length=192)


class ReminderUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    scheduled_at_utc: datetime | None = None
    timezone: str | None = Field(default=None, max_length=64)
    recurrence_rule: str | None = Field(default=None, max_length=64)


class ReminderOut(BaseModel):
    id: str
    user_id: str
    task_id: str | None
    title: str
    scheduled_at_utc: datetime
    timezone: str
    recurrence_rule: str | None
    status: ReminderStatus
    next_occurrence_at_utc: datetime | None
    last_delivery_attempt_at: datetime | None
    delivery_status: str | None
    created_at: datetime
    updated_at: datetime


class ProductivityPreferenceIn(BaseModel):
    timezone: str = Field(default="Asia/Kolkata", max_length=64)
    proactive_cooldown_hours: int = Field(default=12, ge=1, le=168)
    default_reminder_hour: int = Field(default=9, ge=0, le=23)


class ProductivityPreferenceOut(BaseModel):
    user_id: str
    timezone: str
    proactive_cooldown_hours: int
    default_reminder_hour: int
    updated_at: datetime
