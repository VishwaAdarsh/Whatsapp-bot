"""Functional low-risk example tool: timezone-aware date/time lookup."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolPermission


class DateTimeToolInput(BaseModel):
    """Input schema for get_current_datetime."""

    timezone_name: str = Field(
        default="UTC",
        description="IANA timezone name, e.g. 'UTC', 'Asia/Kolkata', 'America/New_York'.",
        max_length=64,
    )


class GetCurrentDateTimeTool(BaseTool):
    """Returns the current date, time, day of week, and ISO timestamp in a requested timezone."""

    name = "get_current_datetime"
    description = (
        "Get the current date, time, and day of the week in a specified IANA timezone "
        "(defaults to UTC)."
    )
    permission = ToolPermission.READ_ONLY
    input_model = DateTimeToolInput

    def run(self, params: DateTimeToolInput) -> str:
        try:
            tz = ZoneInfo(params.timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown IANA timezone '{params.timezone_name}'.") from exc

        now = datetime.now(timezone.utc).astimezone(tz)
        return (
            f"Current datetime in {params.timezone_name}: "
            f"{now.strftime('%Y-%m-%d %H:%M:%S %Z')} ({now.strftime('%A')}), "
            f"ISO: {now.isoformat()}"
        )


def build_default_tool_registry() -> "ToolRegistry":
    """Create and populate the Phase 1 tool registry."""
    from app.tools.base import ToolRegistry

    registry = ToolRegistry()
    registry.register(GetCurrentDateTimeTool())
    return registry
