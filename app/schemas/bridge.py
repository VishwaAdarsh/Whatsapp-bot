"""Pydantic schemas and standardized diagnostics enums for Android bridge events and replies."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ReplyReasonCode(str, Enum):
    """Standardized, machine-readable reason codes for every bridge reply decision."""

    EVENT_RECEIVED = "EVENT_RECEIVED"
    AUTO_REPLY_DISABLED = "AUTO_REPLY_DISABLED"
    AGENT_PAUSED = "AGENT_PAUSED"
    MISSING_CONVERSATION_ID = "MISSING_CONVERSATION_ID"
    NO_REPLY_ACTION = "NO_REPLY_ACTION"
    EMPTY_AI_REPLY = "EMPTY_AI_REPLY"
    AI_PROVIDER_TIMEOUT = "AI_PROVIDER_TIMEOUT"
    AI_PROVIDER_ERROR = "AI_PROVIDER_ERROR"
    AI_RESPONSE_INVALID = "AI_RESPONSE_INVALID"
    CONTACT_AUTO_REPLY_DISABLED = "CONTACT_AUTO_REPLY_DISABLED"
    GROUP_AUTO_REPLY_DISABLED = "GROUP_AUTO_REPLY_DISABLED"
    SENSITIVE_POLICY_BLOCKED = "SENSITIVE_POLICY_BLOCKED"
    RECENT_REPLY_DUPLICATE = "RECENT_REPLY_DUPLICATE"
    REPLY_ECHO_SUPPRESSED = "REPLY_ECHO_SUPPRESSED"
    EVENT_DUPLICATE = "EVENT_DUPLICATE"
    DATABASE_READ_FAILED = "DATABASE_READ_FAILED"
    DATABASE_WRITE_FAILED = "DATABASE_WRITE_FAILED"
    REPLY_QUEUED = "REPLY_QUEUED"
    REPLY_DISPATCHED = "REPLY_DISPATCHED"
    REPLY_EXECUTION_FAILED = "REPLY_EXECUTION_FAILED"
    REMOTE_INPUT_EXPIRED = "REMOTE_INPUT_EXPIRED"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    NON_TEXT_EVENT = "NON_TEXT_EVENT"


class ReplyDecisionStatus(str, Enum):
    QUEUED = "queued"
    SKIPPED = "skipped"
    FAILED = "failed"
    DISPATCHED = "dispatched"


class BridgeEventStage(str, Enum):
    """Observable end-to-end event processing stages."""

    RECEIVED = "RECEIVED"
    AUTHENTICATED = "AUTHENTICATED"
    VALIDATED = "VALIDATED"
    DEDUPLICATED = "DEDUPLICATED"
    CONVERSATION_RESOLVED = "CONVERSATION_RESOLVED"
    CLASSIFIED = "CLASSIFIED"
    AI_PROCESSING = "AI_PROCESSING"
    REPLY_POLICY_CHECK = "REPLY_POLICY_CHECK"
    PROCESSED = "PROCESSED"
    SKIPPED = "SKIPPED"
    REPLY_PERSISTED = "REPLY_PERSISTED"
    REPLY_AVAILABLE = "REPLY_AVAILABLE"
    REPLY_QUEUED = "REPLY_QUEUED"
    ANDROID_DISPATCH_ATTEMPTED = "ANDROID_DISPATCH_ATTEMPTED"
    RETRY_PENDING = "RETRY_PENDING"
    RETRYABLE_FAILURE = "RETRYABLE_FAILURE"
    FAILED = "FAILED"
    PERMANENT_FAILURE = "PERMANENT_FAILURE"
    DISPATCHED = "DISPATCHED"
    REPLY_DISPATCHED = "REPLY_DISPATCHED"


class ReplyInstructionLifecycle(str, Enum):
    """Explicit lifecycle states for a persisted reply instruction."""

    CREATED = "CREATED"
    AVAILABLE = "AVAILABLE"
    DISPATCHING = "DISPATCHING"
    DISPATCHED = "DISPATCHED"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class ReplyDecisionOut(BaseModel):
    """Explicit machine-readable auto-reply evaluation decision."""

    status: ReplyDecisionStatus
    reason_code: ReplyReasonCode
    detail: str | None = None


class CreatePairingCodeRequest(BaseModel):
    device_name: str = Field(..., min_length=1, max_length=128)
    ttl_minutes: int = Field(default=10, ge=1, le=60)


class CreatePairingCodeResponse(BaseModel):
    pairing_code: str
    device_name: str
    expires_at: datetime


class DevicePairRequest(BaseModel):
    pairing_code: str = Field(..., min_length=6, max_length=32)
    device_name: str = Field(..., min_length=1, max_length=128)
    platform: str = Field(default="android", max_length=32)
    os_version: str | None = Field(default=None, max_length=64)
    app_version: str | None = Field(default=None, max_length=32)


class DevicePairResponse(BaseModel):
    device_id: str
    device_token: str
    device_name: str


class DeviceStatusResponse(BaseModel):
    device_id: str
    device_name: str
    is_active: bool
    is_paused: bool
    last_seen_at: datetime | None
    database_connected: bool = True
    agent_paused: bool = False
    enable_bridge_auto_reply: bool = False


class PauseToggleRequest(BaseModel):
    paused: bool


class ReplyActionMetadata(BaseModel):
    action_key: str = Field(..., min_length=1, max_length=128)
    title: str = Field(..., min_length=1, max_length=128)
    supports_free_form: bool = True
    has_pending_intent: bool = True


class NormalizedBridgeEvent(BaseModel):
    """Channel-independent event contract sent by the Android companion bridge."""

    event_id: str = Field(..., min_length=1, max_length=128)
    device_id: str = Field(..., min_length=1, max_length=36)
    source_application: str = Field(..., min_length=1, max_length=128)
    conversation_identifier: str | None = Field(default=None, max_length=255)
    sender_display_name: str | None = Field(default=None, max_length=255)
    message_text: str | None = Field(default=None, max_length=8000)
    event_timestamp: datetime
    event_type: str = Field(default="notification_posted", max_length=64)
    is_group: bool = False
    is_redacted: bool = False
    available_reply_actions: list[ReplyActionMetadata] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    trace_id: str | None = Field(default=None, max_length=64)


class BridgeEventAck(BaseModel):
    event_id: str
    status: str  # "processed" | "duplicate" | "ignored_paused" | "ignored_non_text" | "failed"
    trace_id: str | None = None
    processing_stage: str | None = None
    reply_decision: ReplyDecisionOut | None = None
    session_id: str | None = None
    agent_reply_preview: str | None = None
    pending_reply_id: str | None = None
    pending_reply_text: str | None = None
    conversation_identifier: str | None = None


class PendingReplyInstructionOut(BaseModel):
    reply_id: str
    conversation_identifier: str
    reply_text: str
    created_at: datetime
    trace_id: str | None = None
    event_id: str | None = None
    lifecycle_state: str = ReplyInstructionLifecycle.AVAILABLE.value


class ReplyOutcomeRequest(BaseModel):
    status: str = Field(
        ...,
        pattern="^(accepted|failed|expired|dispatching|dispatch_attempted|dispatched|cancelled|DISPATCHING|DISPATCHED|EXPIRED|FAILED|CANCELLED)$",
    )
    failure_reason: str | None = Field(default=None, max_length=255)
    trace_id: str | None = Field(default=None, max_length=64)


class VoiceIngestAck(BaseModel):
    ingest_id: str
    device_id: str
    filename: str
    content_type: str
    size_bytes: int
    status: str  # "processed" | "duplicate"
    transcript: str | None = None
    detected_language: str | None = None
    transcript_confidence: float | None = None
    is_uncertain: bool = False
    session_id: str | None = None
    agent_reply: str | None = None
    proactive_suggestion: str | None = None
    tts_generated: bool = False
    tts_content_type: str | None = None
    audio_delivery_supported: bool = False
