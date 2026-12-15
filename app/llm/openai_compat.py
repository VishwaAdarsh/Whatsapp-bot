"""Real OpenAI-compatible LLM provider adapter using the official openai SDK."""

from __future__ import annotations

from typing import Any

from openai import OpenAI, OpenAIError

from app.config import Settings
from app.llm.base import (
    LLMMessage,
    LLMProvider,
    LLMProviderError,
    LLMResult,
    LLMToolCall,
    ToolDefinition,
)


class OpenAICompatibleProvider(LLMProvider):
    """Adapter for OpenAI and OpenAI-compatible endpoints (OpenAI, Gemini, Groq, etc.)."""

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: float = 30.0,
    ) -> None:
        if not api_key.strip():
            raise LLMProviderError(
                "LLM_API_KEY is not configured. Set LLM_API_KEY in your environment or .env file."
            )
        self.provider_name = "openai_compatible"
        self.model_name = model
        self._client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_seconds,
        )

    def generate(
        self,
        messages: list[LLMMessage],
        tools: list[ToolDefinition] | None = None,
        json_mode: bool = False,
    ) -> LLMResult:
        api_messages = [self._to_api_message(m) for m in messages]
        api_tools = [self._to_api_tool(t) for t in tools] if tools else None

        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "messages": api_messages,
        }
        if json_mode and not api_tools:
            kwargs["response_format"] = {"type": "json_object"}
        if api_tools:
            kwargs["tools"] = api_tools
            kwargs["tool_choice"] = "auto"

        try:
            response = self._client.chat.completions.create(**kwargs)
        except OpenAIError as exc:
            raise LLMProviderError(f"LLM provider request failed: {exc.__class__.__name__}") from exc

        if not response.choices:
            raise LLMProviderError("LLM provider returned no choices.")

        choice = response.choices[0]
        msg = choice.message
        parsed_calls: list[LLMToolCall] = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                parsed_calls.append(
                    LLMToolCall(
                        id=tc.id,
                        name=tc.function.name,
                        arguments_json=tc.function.arguments or "{}",
                    )
                )

        return LLMResult(
            content=msg.content,
            tool_calls=parsed_calls,
            model=response.model or self.model_name,
            provider=self.provider_name,
            finish_reason=choice.finish_reason or "stop",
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


def build_llm_provider(settings: Settings) -> LLMProvider:
    """Factory that builds the configured LLMProvider from Settings."""
    provider = settings.llm_provider.strip().lower()
    if provider == "openai_compatible":
        return OpenAICompatibleProvider(
            api_key=settings.llm_api_key.get_secret_value(),
            model=settings.llm_model,
            base_url=settings.llm_base_url,
            timeout_seconds=settings.llm_timeout_seconds,
        )
    if provider == "sarvam":
        from app.llm.sarvam_provider import SarvamAIProvider

        api_key = (
            settings.sarvam_api_key.get_secret_value()
            or settings.llm_api_key.get_secret_value()
        )
        return SarvamAIProvider(
            api_key=api_key,
            model=settings.llm_model,
            timeout_seconds=settings.llm_timeout_seconds,
        )
    raise LLMProviderError(f"Unsupported LLM_PROVIDER: {settings.llm_provider}")
