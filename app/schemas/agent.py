"""Channel-agnostic request and response schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from pydantic import BaseModel, Field


class NormalizedInput(BaseModel):
    """Channel-independent input passed to the AgentOrchestrator."""

    session_id: str | None = Field(default=None, max_length=36)
    channel: str = Field(default="internal", min_length=1, max_length=64)
    external_user_id: str | None = Field(default=None, max_length=128)
    message: str = Field(..., min_length=1, max_length=8000)
    metadata: dict[str, Any] | None = None


class ToolCallRecord(BaseModel):
    """Summary of a tool invocation executed during an agent turn."""

    tool_name: str
    arguments: dict[str, Any]
    success: bool
    output: str


class AgentResponse(BaseModel):
    """Structured response returned by the AgentOrchestrator."""

    session_id: str
    message_id: str
    reply: str
    model: str
    provider: str
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)


class SessionOut(BaseModel):
    """Public session representation."""

    id: str
    channel: str
    external_user_id: str | None
    title: str | None
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    """Public message representation."""

    id: str
    session_id: str
    role: str
    content: str
    created_at: datetime


class SessionDetailOut(SessionOut):
    """Session with its recent messages."""

    messages: list[MessageOut] = Field(default_factory=list)
