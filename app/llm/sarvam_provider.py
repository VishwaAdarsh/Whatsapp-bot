"""Sarvam AI LLM provider adapter using the official sarvamai SDK."""

from __future__ import annotations

import random
import time
from typing import Any

import httpx
from sarvamai import SarvamAI

from app.llm.base import (
    LLMErrorCategory,
    LLMMessage,
    LLMProvider,
    LLMProviderError,
    LLMResult,
    LLMToolCall,
    ToolDefinition,
)
from app.observability import metrics


class SarvamAIProvider(LLMProvider):
    """Adapter for Sarvam AI Chat Completions (e.g., sarvam-105b) with retries & classification."""

    def __init__(
        self,
        api_key: str,
        model: str = "sarvam-105b",
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
    ) -> None:
        if not api_key.strip():
            raise LLMProviderError(
                "SARVAM_API_KEY is not configured. Set SARVAM_API_KEY in your environment or .env file.",
                error_category=LLMErrorCategory.PROVIDER_ERROR,
                retryable=False,
                status_code=502,
            )
        self.provider_name = "sarvam"
        self.model_name = model
        self._max_retries = max_retries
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

        t0 = time.perf_counter()
        response: Any = None
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.chat.completions(**kwargs)
                break
            except (httpx.TimeoutException, TimeoutError) as exc:
                last_exc = exc
                if attempt >= self._max_retries:
                    metrics.inc("ai_provider_errors_total", provider="sarvam", reason_code="AI_PROVIDER_TIMEOUT")
                    raise LLMProviderError(
                        "Sarvam AI request timed out.",
                        error_category=LLMErrorCategory.TIMEOUT,
                        retryable=True,
                        status_code=504,
                    ) from exc
                self._backoff_sleep(attempt)
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt >= self._max_retries:
                    metrics.inc("ai_provider_errors_total", provider="sarvam", reason_code="AI_PROVIDER_ERROR")
                    raise LLMProviderError(
                        f"Sarvam AI network transport failed: {exc.__class__.__name__}",
                        error_category=LLMErrorCategory.PROVIDER_ERROR,
                        retryable=True,
                        status_code=503,
                    ) from exc
                self._backoff_sleep(attempt)
            except Exception as exc:
                last_exc = exc
                status_val = getattr(exc, "status_code", None)
                is_transient = status_val in (429, 500, 502, 503, 504)
                if is_transient and attempt < self._max_retries:
                    self._backoff_sleep(attempt)
                    continue
                metrics.inc("ai_provider_errors_total", provider="sarvam", reason_code="AI_PROVIDER_ERROR")
                raise LLMProviderError(
                    f"Sarvam AI request failed: {exc.__class__.__name__}",
                    error_category=LLMErrorCategory.PROVIDER_ERROR,
                    retryable=bool(is_transient),
                    status_code=503 if is_transient else 502,
                ) from exc

        metrics.observe_duration("ai_generation_duration_seconds", time.perf_counter() - t0, provider="sarvam")
        if response is None:
            metrics.inc("ai_provider_errors_total", provider="sarvam", reason_code="AI_PROVIDER_ERROR")
            raise LLMProviderError(
                f"Sarvam AI failed after retries: {last_exc.__class__.__name__ if last_exc else 'unknown'}",
                error_category=LLMErrorCategory.PROVIDER_ERROR,
                retryable=True,
                status_code=503,
            )

        choices = getattr(response, "choices", None)
        if not choices:
            metrics.inc("ai_provider_errors_total", provider="sarvam", reason_code="AI_RESPONSE_INVALID")
            raise LLMProviderError(
                "Sarvam AI returned no choices.",
                error_category=LLMErrorCategory.INVALID_RESPONSE,
                retryable=False,
                status_code=502,
            )

        choice = choices[0]
        msg = getattr(choice, "message", None)
        if msg is None:
            metrics.inc("ai_provider_errors_total", provider="sarvam", reason_code="AI_RESPONSE_INVALID")
            raise LLMProviderError(
                "Sarvam AI response choice lacked a message object.",
                error_category=LLMErrorCategory.INVALID_RESPONSE,
                retryable=False,
                status_code=502,
            )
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
    def _backoff_sleep(attempt: int) -> None:
        base = 0.4 * (2**attempt)
        jitter = random.uniform(0.0, 0.25)
        time.sleep(base + jitter)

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
