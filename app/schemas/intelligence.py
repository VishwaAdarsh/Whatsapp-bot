"""Structured schemas for Phase 3 intent classification, entities, contacts, and memory."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class IntentCategory(str, Enum):
    GREETING = "GREETING"
    GENERAL_QUESTION = "GENERAL_QUESTION"
    INFORMATION_REQUEST = "INFORMATION_REQUEST"
    STATEMENT = "STATEMENT"
    REPLY_REQUEST = "REPLY_REQUEST"
    THIRD_PARTY_MESSAGE_REQUEST = "THIRD_PARTY_MESSAGE_REQUEST"
    TASK_REQUEST = "TASK_REQUEST"
    REMINDER_REQUEST = "REMINDER_REQUEST"
    COMMITMENT = "COMMITMENT"
    FOLLOW_UP = "FOLLOW_UP"
    MEMORY_UPDATE = "MEMORY_UPDATE"
    MEMORY_RECALL = "MEMORY_RECALL"
    AMBIGUOUS_REQUEST = "AMBIGUOUS_REQUEST"


class MemoryCategory(str, Enum):
    USER_PREFERENCE = "USER_PREFERENCE"
    PERSONAL_FACT = "PERSONAL_FACT"
    IMPORTANT_CONTEXT = "IMPORTANT_CONTEXT"
    CONTACT_CONTEXT = "CONTACT_CONTEXT"
    ONGOING_GOAL = "ONGOING_GOAL"
    RECURRING_PATTERN = "RECURRING_PATTERN"


class MemorySourceType(str, Enum):
    USER_STATED = "user_stated"
    MODEL_INFERRED = "model_inferred"


class ExtractedTimeInfo(BaseModel):
    raw_expression: str | None = None
    normalized_iso: str | None = None
    timezone: str = "Asia/Kolkata"
    is_ambiguous: bool = False
    ambiguity_note: str | None = None


class ExtractedEntities(BaseModel):
    people: list[str] = Field(default_factory=list)
    contact_names: list[str] = Field(default_factory=list)
    dates: list[str] = Field(default_factory=list)
    times: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    organizations: list[str] = Field(default_factory=list)
    tasks: list[str] = Field(default_factory=list)
    deadlines: list[str] = Field(default_factory=list)
    commitments: list[str] = Field(default_factory=list)


class MemoryCandidate(BaseModel):
    category: MemoryCategory
    content: str = Field(..., min_length=1, max_length=2000)
    source_type: MemorySourceType = MemorySourceType.USER_STATED
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    operation: str = Field(default="upsert", pattern="^(upsert|delete)$")


class IntentClassificationResult(BaseModel):
    intent: IntentCategory
    confidence: float = Field(..., ge=0.0, le=1.0)
    entities: ExtractedEntities = Field(default_factory=ExtractedEntities)
    referenced_contact: str | None = None
    time_information: ExtractedTimeInfo | None = None
    extracted_action: str | None = None
    ambiguity_reason: str | None = None
    requires_clarification: bool = False
    detected_language: str = "en"  # en | hi | hinglish | mixed
    proactive_suggestion: str | None = None
    memory_candidate: MemoryCandidate | None = None
    original_message: str = ""


class ContactCandidateOut(BaseModel):
    id: str
    display_name: str
    relationship_label: str | None = None
    phone_e164: str | None = None
    match_score: float


class ContactResolutionResult(BaseModel):
    status: str  # "resolved" | "ambiguous" | "unresolved" | "not_applicable"
    query: str | None = None
    confidence: float = 0.0
    resolved_contact: ContactCandidateOut | None = None
    candidates: list[ContactCandidateOut] = Field(default_factory=list)
    clarification_prompt: str | None = None


class ContactCreateIn(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=255)
    aliases: list[str] = Field(default_factory=list)
    phone_e164: str | None = Field(default=None, max_length=32)
    relationship_label: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)
    auto_reply_enabled: bool = False


class ContactOut(BaseModel):
    id: str
    user_id: str
    display_name: str
    aliases: list[str]
    phone_e164: str | None
    relationship_label: str | None
    notes: str | None
    auto_reply_enabled: bool = False
    created_at: datetime


class MemoryCreateIn(BaseModel):
    category: MemoryCategory
    content: str = Field(..., min_length=1, max_length=2000)
    source_type: MemorySourceType = MemorySourceType.USER_STATED
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    contact_id: str | None = None
    retention_policy: str = "persistent"


class MemoryUpdateIn(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)


class MemoryOut(BaseModel):
    id: str
    user_id: str
    category: MemoryCategory
    content: str
    source_type: MemorySourceType
    confidence: float
    is_active: bool
    contact_id: str | None
    created_at: datetime
    updated_at: datetime
    last_accessed_at: datetime | None
    metadata: dict[str, Any] = Field(default_factory=dict)
