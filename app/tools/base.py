"""Modular tool registry with schema validation, permissions, and safe execution."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Any

from pydantic import BaseModel, ValidationError

from app.llm.base import ToolDefinition


class ToolPermission(str, Enum):
    """Permission classification for tools."""

    READ_ONLY = "read_only"
    LOW_RISK_INTERNAL = "low_risk_internal"
    REQUIRES_APPROVAL = "requires_approval"
    RESTRICTED = "restricted"


@dataclass(frozen=True)
class ToolExecutionResult:
    """Structured outcome of executing a tool."""

    tool_name: str
    success: bool
    output: str
    error: str | None = None


class BaseTool(ABC):
    """Abstract base class for all agent tools."""

    name: str
    description: str
    permission: ToolPermission = ToolPermission.READ_ONLY
    input_model: type[BaseModel]

    def to_definition(self) -> ToolDefinition:
        """Export tool metadata and JSON schema for the LLM provider."""
        return ToolDefinition(
            name=self.name,
            description=self.description,
            parameters_schema=self.input_model.model_json_schema(),
        )

    @abstractmethod
    def run(self, params: BaseModel) -> str:
        """Execute the tool with validated parameters."""


class ToolRegistry:
    """Registry that discovers, validates, and safely executes tools."""

    def __init__(self) -> None:
        self._tools: dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Duplicate tool registration: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> BaseTool | None:
        return self._tools.get(name)

    def list_definitions(self) -> list[ToolDefinition]:
        return [tool.to_definition() for tool in self._tools.values()]

    def execute(self, name: str, raw_arguments_json: str, approved: bool = False) -> ToolExecutionResult:
        """Validate arguments and execute a registered tool without raising unhandled errors."""
        tool = self._tools.get(name)
        if tool is None:
            return ToolExecutionResult(
                tool_name=name,
                success=False,
                output=f"Error: Unknown tool '{name}'.",
                error="unknown_tool",
            )

        if tool.permission == ToolPermission.RESTRICTED:
            return ToolExecutionResult(
                tool_name=name,
                success=False,
                output=f"Error: Tool '{name}' is restricted and cannot be executed autonomously.",
                error="permission_denied",
            )

        if tool.permission == ToolPermission.REQUIRES_APPROVAL and not approved:
            return ToolExecutionResult(
                tool_name=name,
                success=False,
                output=f"Error: Tool '{name}' requires explicit owner approval before execution.",
                error="approval_required",
            )

        try:
            parsed_raw: Any = json.loads(raw_arguments_json or "{}")
            if not isinstance(parsed_raw, dict):
                raise ValueError("Tool arguments must be a JSON object.")
            validated = tool.input_model.model_validate(parsed_raw)
        except (json.JSONDecodeError, ValidationError, ValueError) as exc:
            return ToolExecutionResult(
                tool_name=name,
                success=False,
                output=f"Error: Invalid arguments for '{name}': {exc}",
                error="validation_error",
            )

        try:
            result_text = tool.run(validated)
            return ToolExecutionResult(tool_name=name, success=True, output=result_text)
        except Exception as exc:
            return ToolExecutionResult(
                tool_name=name,
                success=False,
                output=f"Error: Tool '{name}' failed: {exc}",
                error="execution_error",
            )
