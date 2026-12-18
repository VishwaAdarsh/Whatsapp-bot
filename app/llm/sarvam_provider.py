"""Sarvam AI LLM provider adapter using the official sarvamai SDK."""

from __future__ import annotations

from typing import Any

from sarvamai import SarvamAI

from app.llm.base import (
    LLMMessage,
    LLMProvider,
    LLMProviderError,
    LLMResult,
    LLMToolCall,
    ToolDefinition,
)


class SarvamAIProvider(LLMProvider):
    """Adapter for Sarvam AI Chat Completions (e.g., sarvam-105b)."""

    def __init__(
        self,
        api_key: str,
        model: str = "sarvam-105b",
        timeout_seconds: float = 30.0,
    ) -> None:
        if not api_key.strip():
            raise LLMProviderError(
                "SARVAM_API_KEY is not configured. Set SARVAM_API_KEY in your environment or .env file."
            )
        self.provider_name = "sarvam"
        self.model_name = model
        self._client = SarvamAI(
            api_subscription_key=api_key,
            timeout=timeout_seconds,
        )

    def generate(
        self,
        messages: list[LLMMessage],
        tools: list[ToolDefinition] | None = None,
        json_mode: bool = False,
    ) -> LLMResult:
        api_messages = [self._to_api_message(m) for m in messages]
        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "messages": api_messages,
            "max_tokens": 4096,
        }
        if json_mode and not tools:
            kwargs["response_format"] = {"type": "json_object"}
        else:
            kwargs["reasoning_effort"] = "low"
        if tools:
            kwargs["tools"] = [self._to_api_tool(t) for t in tools]
            kwargs["tool_choice"] = "auto"

        try:
            response = self._client.chat.completions(**kwargs)
        except Exception as exc:
            raise LLMProviderError(f"Sarvam AI request failed: {exc.__class__.__name__}") from exc

        choices = getattr(response, "choices", None)
        if not choices:
            raise LLMProviderError("Sarvam AI returned no choices.")

        choice = choices[0]
        msg = choice.message
        parsed_calls: list[LLMToolCall] = []
        raw_tool_calls = getattr(msg, "tool_calls", None) or []
        for tc in raw_tool_calls:
            fn = getattr(tc, "function", None)
            if fn is not None:
                parsed_calls.append(
                    LLMToolCall(
                        id=getattr(tc, "id", "call_0"),
                        name=getattr(fn, "name", ""),
                        arguments_json=getattr(fn, "arguments", None) or "{}",
                    )
                )

        return LLMResult(
            content=getattr(msg, "content", None),
            tool_calls=parsed_calls,
            model=getattr(response, "model", None) or self.model_name,
            provider=self.provider_name,
            finish_reason=getattr(choice, "finish_reason", None) or "stop",
        )

    @staticmethod
    def _to_api_message(msg: LLMMessage) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": msg.role}
        if msg.content is not None:
            payload["content"] = msg.content
        if msg.role == "tool" and msg.tool_call_id:
            payload["tool_call_id"] = msg.tool_call_id
        if msg.role == "assistant" and msg.tool_calls:
            payload["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": tc.arguments_json},
                }
                for tc in msg.tool_calls
            ]
        return payload

    @staticmethod
    def _to_api_tool(tool: ToolDefinition) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters_schema,
            },
        }
