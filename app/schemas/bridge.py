"""Pydantic schemas for Phase 2 Android companion pairing and normalized bridge events."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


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


class PauseToggleRequest(BaseModel):
    paused: bool


class ReplyActionMetadata(BaseModel):
    action_key: str = Field(..., min_length=1, max_length=128)
    title: str = Field(..., min_length=1, max_length=128)
    supports_free_form: bool = True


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


class BridgeEventAck(BaseModel):
    event_id: str
    status: str  # "processed" | "duplicate" | "ignored_paused" | "ignored_non_text"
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


class ReplyOutcomeRequest(BaseModel):
    status: str = Field(..., pattern="^(accepted|failed|expired)$")
    failure_reason: str | None = Field(default=None, max_length=255)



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
