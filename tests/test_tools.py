"""Tests for ToolRegistry discovery, execution, validation, and permission boundaries."""

from __future__ import annotations

from pydantic import BaseModel

from app.tools.base import BaseTool, ToolPermission, ToolRegistry
from app.tools.datetime_tool import build_default_tool_registry


class _DummyInput(BaseModel):
    value: str = "ok"


class _RestrictedTool(BaseTool):
    name = "restricted_action"
    description = "Should never run autonomously."
    permission = ToolPermission.RESTRICTED
    input_model = _DummyInput

    def run(self, params: _DummyInput) -> str:
        return params.value


def test_default_registry_discovers_and_executes_datetime_tool() -> None:
    registry = build_default_tool_registry()
    names = [d.name for d in registry.list_definitions()]
    assert "get_current_datetime" in names

    res = registry.execute("get_current_datetime", '{"timezone_name": "Asia/Kolkata"}')
    assert res.success is True
    assert "Asia/Kolkata" in res.output
    assert "ISO:" in res.output


def test_tool_error_handling_for_bad_args_and_unknown_tool() -> None:
    registry = build_default_tool_registry()

    bad_tz = registry.execute("get_current_datetime", '{"timezone_name": "Mars/Olympus"}')
    assert bad_tz.success is False
    assert bad_tz.error == "execution_error"

    bad_json = registry.execute("get_current_datetime", "{not-json")
    assert bad_json.success is False
    assert bad_json.error == "validation_error"

    unknown = registry.execute("does_not_exist", "{}")
    assert unknown.success is False
    assert unknown.error == "unknown_tool"


class _ApprovalTool(BaseTool):
    name = "approval_action"
    description = "Requires explicit approval."
    permission = ToolPermission.REQUIRES_APPROVAL
    input_model = _DummyInput

    def run(self, params: _DummyInput) -> str:
        return f"approved:{params.value}"


def test_restricted_tool_blocked_by_registry() -> None:
    registry = ToolRegistry()
    registry.register(_RestrictedTool())

    res = registry.execute("restricted_action", '{"value": "secret"}')
    assert res.success is False
    assert res.error == "permission_denied"


def test_requires_approval_tool_blocked_unless_approved() -> None:
    registry = ToolRegistry()
    registry.register(_ApprovalTool())

    blocked = registry.execute("approval_action", '{"value": "hi"}')
    assert blocked.success is False
    assert blocked.error == "approval_required"

    allowed = registry.execute("approval_action", '{"value": "hi"}', approved=True)
    assert allowed.success is True
    assert allowed.output == "approved:hi"
