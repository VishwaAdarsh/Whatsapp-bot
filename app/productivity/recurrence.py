"""Safe recurrence rule parsing and timezone/DST-aware next-occurrence calculation."""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_WEEKDAY_MAP = {
    "MON": 0,
    "TUE": 1,
    "WED": 2,
    "THU": 3,
    "FRI": 4,
    "SAT": 5,
    "SUN": 6,
}

_RULE_RE = re.compile(
    r"^(DAILY|WEEKDAYS|WEEKLY:(?:MON|TUE|WED|THU|FRI|SAT|SUN)|MONTHLY:(?:[1-9]|[12]\d|3[01]))@([01]\d|2[0-3]):([0-5]\d)$"
)


class InvalidRecurrenceError(ValueError):
    """Raised when a recurrence rule or timezone is invalid."""


def validate_timezone(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise InvalidRecurrenceError(f"Unknown timezone: {tz_name}") from exc


def validate_recurrence_rule(rule: str | None) -> str | None:
    if rule is None or not rule.strip():
        return None
    normalized = rule.strip().upper()
    if not _RULE_RE.match(normalized):
        raise InvalidRecurrenceError(
            f"Invalid recurrence rule '{rule}'. Expected DAILY@HH:MM, WEEKDAYS@HH:MM, "
            "WEEKLY:<DAY>@HH:MM, or MONTHLY:<1-31>@HH:MM."
        )
    return normalized


def compute_next_occurrence_utc(
    current_utc: datetime,
    recurrence_rule: str,
    timezone_name: str,
) -> datetime:
    """Compute the next occurrence in UTC while preserving local wall-clock time across DST."""
    rule = validate_recurrence_rule(recurrence_rule)
    if rule is None:
        raise InvalidRecurrenceError("Recurrence rule cannot be empty.")
    tz = validate_timezone(timezone_name)

    base_utc = (
        current_utc.replace(tzinfo=timezone.utc)
        if current_utc.tzinfo is None
        else current_utc.astimezone(timezone.utc)
    )
    local_now = base_utc.astimezone(tz)

    freq_part, time_part = rule.split("@", 1)
    hour, minute = (int(x) for x in time_part.split(":"))

    if freq_part == "DAILY":
        next_date = (local_now + timedelta(days=1)).date()
        next_local = datetime(next_date.year, next_date.month, next_date.day, hour, minute, tzinfo=tz)
        return next_local.astimezone(timezone.utc)

    if freq_part == "WEEKDAYS":
        candidate = local_now.date() + timedelta(days=1)
        while candidate.weekday() >= 5:
            candidate += timedelta(days=1)
        next_local = datetime(candidate.year, candidate.month, candidate.day, hour, minute, tzinfo=tz)
        return next_local.astimezone(timezone.utc)

    if freq_part.startswith("WEEKLY:"):
        target_wd = _WEEKDAY_MAP[freq_part.split(":", 1)[1]]
        days_ahead = (target_wd - local_now.weekday()) % 7
        if days_ahead == 0:
            days_ahead = 7
        candidate = local_now.date() + timedelta(days=days_ahead)
        next_local = datetime(candidate.year, candidate.month, candidate.day, hour, minute, tzinfo=tz)
        return next_local.astimezone(timezone.utc)

    if freq_part.startswith("MONTHLY:"):
        target_day = int(freq_part.split(":", 1)[1])
        year = local_now.year
        month = local_now.month + 1
        if month > 12:
            month = 1
            year += 1
        # Clamp non-existent dates (e.g., 31st in Feb/Apr) to the last valid day of that month
        max_day = calendar.monthrange(year, month)[1]
        clamped_day = min(target_day, max_day)
        next_local = datetime(year, month, clamped_day, hour, minute, tzinfo=tz)
        return next_local.astimezone(timezone.utc)

    raise InvalidRecurrenceError(f"Unsupported recurrence rule: {recurrence_rule}")
