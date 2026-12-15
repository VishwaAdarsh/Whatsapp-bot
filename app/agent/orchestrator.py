"""Central AgentOrchestrator, decoupled from FastAPI and channel adapters."""

from __future__ import annotations

import json
from typing import Any

from app.db.repository import SessionRepository
from app.llm.base import LLMMessage, LLMProvider, LLMProviderError
from app.logging_config import get_logger
from app.schemas.agent import AgentResponse, NormalizedInput, ToolCallRecord
from app.tools.base import ToolRegistry

logger = get_logger(__name__)


class SessionNotFoundError(LookupError):
    """Raised when a caller references a non-existent session_id."""


class SessionAccessError(PermissionError):
    """Raised when a caller attempts to access a session belonging to another channel/user."""


_SYSTEM_PROMPT = (
    "You are a helpful, accurate, and security-conscious personal AI assistant. "
    "Distinguish ordinary statements from explicit instructions. "
    "Never fabricate information or claim an action succeeded without evidence. "
    "Use available tools when needed to answer accurately."
)


class AgentOrchestrator:
    """Coordinates session lookup, context retrieval, LLM calls, tool execution, and persistence."""

    def __init__(
        self,
        repository: SessionRepository,
        llm_provider: LLMProvider,
        tool_registry: ToolRegistry,
        max_context_messages: int = 20,
        max_tool_iterations: int = 5,
    ) -> None:
        self._repo = repository
        self._llm = llm_provider
        self._tools = tool_registry
        self._max_context_messages = max_context_messages
        self._max_tool_iterations = max_tool_iterations

    def handle_turn(self, payload: NormalizedInput) -> AgentResponse:
        """Process one normalized user turn end-to-end."""
        session = self._resolve_or_create_session(payload)

        # Persist incoming user message first
        self._repo.add_message(
            session_id=session.id,
            role="user",
            content=payload.message,
            metadata_json=payload.metadata,
        )

        # Retrieve recent conversation context
        history = self._repo.get_recent_messages(
            session_id=session.id,
            limit=self._max_context_messages,
        )
        llm_messages: list[LLMMessage] = [LLMMessage(role="system", content=_SYSTEM_PROMPT)]
        for msg in history:
            llm_messages.append(LLMMessage(role=msg.role, content=msg.content))

        tool_defs = self._tools.list_definitions()
        executed_tools: list[ToolCallRecord] = []
        seen_calls: dict[tuple[str, str], str] = {}
        final_reply: str | None = None
        used_model = self._llm.model_name
        used_provider = self._llm.provider_name

        for iteration in range(self._max_tool_iterations):
            try:
                result = self._llm.generate(messages=llm_messages, tools=tool_defs or None)
            except LLMProviderError as exc:
                self._repo.record_audit(
                    event_type="llm_error",
                    status="failed",
                    session_id=session.id,
                    detail_json={"error": str(exc), "iteration": iteration},
                )
                raise

            used_model = result.model or used_model
            used_provider = result.provider or used_provider

            if not result.tool_calls:
                final_reply = (result.content or "").strip()
                break

            # Append assistant tool-call message to transient LLM conversation
            llm_messages.append(
                LLMMessage(
                    role="assistant",
                    content=result.content,
                    tool_calls=result.tool_calls,
                )
            )

            for tc in result.tool_calls:
                call_key = (tc.name, tc.arguments_json or "{}")
                if call_key in seen_calls:
                    llm_messages.append(
                        LLMMessage(
                            role="tool",
                            content=(
                                f"Duplicate tool call skipped; previous output: {seen_calls[call_key]}"
                            ),
                            tool_call_id=tc.id,
                        )
                    )
                    continue

                exec_result = self._tools.execute(tc.name, tc.arguments_json)
                seen_calls[call_key] = exec_result.output
                parsed_args = _safe_parse_args(tc.arguments_json)
                executed_tools.append(
                    ToolCallRecord(
                        tool_name=tc.name,
                        arguments=parsed_args,
                        success=exec_result.success,
                        output=exec_result.output,
                    )
                )
                self._repo.record_audit(
                    event_type="tool_execution",
                    status="success" if exec_result.success else "failed",
                    session_id=session.id,
                    detail_json={
                        "tool_name": tc.name,
                        "success": exec_result.success,
                        "error": exec_result.error,
                    },
                )
                llm_messages.append(
                    LLMMessage(
                        role="tool",
                        content=exec_result.output,
                        tool_call_id=tc.id,
                    )
                )

        if final_reply is None:
            final_reply = "I reached the tool execution limit before completing a final response."

        assistant_msg = self._repo.add_message(
            session_id=session.id,
            role="assistant",
            content=final_reply,
            metadata_json={"model": used_model, "provider": used_provider},
        )

        self._repo.record_audit(
            event_type="agent_turn",
            status="success",
            session_id=session.id,
            detail_json={
                "channel": payload.channel,
                "tool_call_count": len(executed_tools),
                "model": used_model,
            },
        )
        logger.info(
            "Agent turn completed",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "channel": payload.channel,
                    "tool_call_count": len(executed_tools),
                }
            },
        )

        return AgentResponse(
            session_id=session.id,
            message_id=assistant_msg.id,
            reply=final_reply,
            model=used_model,
            provider=used_provider,
            tool_calls=executed_tools,
        )

    def _resolve_or_create_session(self, payload: NormalizedInput):
        if payload.session_id:
            existing = self._repo.get_session(payload.session_id)
            if existing is None:
                raise SessionNotFoundError(f"Session '{payload.session_id}' not found.")
            if existing.channel != payload.channel:
                raise SessionAccessError("Session channel mismatch.")
            if (
                existing.external_user_id is not None
                and payload.external_user_id != existing.external_user_id
            ):
                raise SessionAccessError("Session user mismatch.")
            return existing
        return self._repo.create_session(
            channel=payload.channel,
            external_user_id=payload.external_user_id,
        )


def _safe_parse_args(raw_json: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_json or "{}")
        return parsed if isinstance(parsed, dict) else {"raw": parsed}
    except json.JSONDecodeError:
        return {"raw": raw_json}
