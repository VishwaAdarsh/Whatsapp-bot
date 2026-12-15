"""Provider-independent LLM interface and normalized data types."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ToolDefinition:
    """Normalized tool schema passed to an LLM provider."""

    name: str
    description: str
    parameters_schema: dict[str, Any]


@dataclass(frozen=True)
class LLMToolCall:
    """Normalized tool call requested by an LLM."""

    id: str
    name: str
    arguments_json: str


@dataclass(frozen=True)
class LLMMessage:
    """Normalized message in the LLM conversation history."""

    role: str  # "system" | "user" | "assistant" | "tool"
    content: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[LLMToolCall] = field(default_factory=list)


@dataclass(frozen=True)
class LLMResult:
    """Normalized response from an LLM provider."""

    content: str | None
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    model: str = ""
    provider: str = ""
    finish_reason: str = "stop"


class LLMProviderError(RuntimeError):
    """Raised when an LLM provider request fails or is misconfigured."""


class LLMProvider(ABC):
    """Abstract base class for all LLM vendor adapters."""

    provider_name: str
    model_name: str

    @abstractmethod
    def generate(
        self,
        messages: list[LLMMessage],
        tools: list[ToolDefinition] | None = None,
        json_mode: bool = False,
    ) -> LLMResult:
        """Generate a completion (and optional tool calls) from normalized messages."""
