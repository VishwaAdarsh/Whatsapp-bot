"""Timezone-aware relative date and time normalizer (English, Hindi, Hinglish)."""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.schemas.intelligence import ExtractedTimeInfo

_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

_NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "ek": 1,
    "do": 2,
    "teen": 3,
}


def normalize_relative_time(
    expression: str | None,
    timezone_name: str = "Asia/Kolkata",
    reference_utc: datetime | None = None,
) -> ExtractedTimeInfo | None:
    """Normalize common relative time phrases without inventing exact times for vague phrases."""
    if not expression or not expression.strip():
        return None

    raw = expression.strip()
    lower = raw.lower()

    try:
        tz = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("UTC")
        timezone_name = "UTC"

    now_local = (reference_utc or datetime.now(timezone.utc)).astimezone(tz)

    # 0. "in N minutes" / "after N minutes"
    mins_match = re.search(r"\b(?:in|after)\s+(\d+)\s+(?:minutes?|mins?)\b", lower)
    if mins_match:
        mins = int(mins_match.group(1))
        target = now_local + timedelta(minutes=mins)
        return ExtractedTimeInfo(
            raw_expression=raw,
            normalized_iso=target.isoformat(),
            timezone=timezone_name,
            is_ambiguous=False,
        )

    # 1. "in N hours" / "after N hours" / "N ghante mein"
    hours_match = re.search(r"\b(?:(?:in|after)\s+)?(\d+|one|two|three|four|five|six|ek|do|teen)\s+(?:hours?|hrs?|ghante)\b", lower)
    if hours_match:
        token = hours_match.group(1)
        hours = int(token) if token.isdigit() else _NUMBER_WORDS.get(token, 1)
        target = now_local + timedelta(hours=hours)
        return ExtractedTimeInfo(
            raw_expression=raw,
            normalized_iso=target.isoformat(),
            timezone=timezone_name,
            is_ambiguous=False,
        )

    # 2. "end of this month"
    if "end of this month" in lower or "month end" in lower:
        last_day = calendar.monthrange(now_local.year, now_local.month)[1]
        target = datetime(now_local.year, now_local.month, last_day, 18, 0, tzinfo=tz)
        return ExtractedTimeInfo(
            raw_expression=raw,
            normalized_iso=target.isoformat(),
            timezone=timezone_name,
            is_ambiguous=True,
            ambiguity_note="Resolved to last day of current month; exact time defaulted to 18:00.",
        )

    # 3. "this evening" / "aaj shaam" / "tomorrow evening"
    if "tomorrow evening" in lower or "kal shaam" in lower:
        d = (now_local + timedelta(days=1)).date()
        target = datetime(d.year, d.month, d.day, 18, 0, tzinfo=tz)
        return ExtractedTimeInfo(
            raw_expression=raw,
            normalized_iso=target.isoformat(),
            timezone=timezone_name,
            is_ambiguous=True,
            ambiguity_note="Tomorrow evening approximated to 18:00 local time.",
        )

    if "this evening" in lower or "aaj shaam" in lower:
        target = now_local.replace(hour=18, minute=0, second=0, microsecond=0)
        return ExtractedTimeInfo(
            raw_expression=raw,
            normalized_iso=target.isoformat(),
            timezone=timezone_name,
            is_ambiguous=True,
            ambiguity_note="Evening approximated to 18:00 local time; exact time not specified.",
        )

    # 3. "tomorrow" / "kal"
    if re.search(r"\b(tomorrow|kal)\b", lower):
        target_date = (now_local + timedelta(days=1)).date()
        parsed_time = _extract_clock_time(lower)
        if parsed_time is not None:
            hour, minute = parsed_time
            dt = datetime(
                target_date.year, target_date.month, target_date.day, hour, minute, tzinfo=tz
            )
            return ExtractedTimeInfo(
                raw_expression=raw,
                normalized_iso=dt.isoformat(),
                timezone=timezone_name,
                is_ambiguous=False,
            )
        return ExtractedTimeInfo(
            raw_expression=raw,
            normalized_iso=target_date.isoformat(),
            timezone=timezone_name,
            is_ambiguous=True,
            ambiguity_note="Date resolved to tomorrow; exact time of day not specified.",
        )

    # 4. "next <weekday>"
    for day_name, day_idx in _WEEKDAYS.items():
        if f"next {day_name}" in lower:
            days_ahead = (day_idx - now_local.weekday()) % 7
            if days_ahead == 0:
                days_ahead = 7
            target_date = (now_local + timedelta(days=days_ahead)).date()
            return ExtractedTimeInfo(
                raw_expression=raw,
                normalized_iso=target_date.isoformat(),
                timezone=timezone_name,
                is_ambiguous=True,
                ambiguity_note=f"Resolved to upcoming {day_name.title()}; exact time not specified.",
            )

    # 5. "last <weekday>"
    for day_name, day_idx in _WEEKDAYS.items():
        if f"last {day_name}" in lower:
            days_back = (now_local.weekday() - day_idx) % 7
            if days_back == 0:
                days_back = 7
            target_date = (now_local - timedelta(days=days_back)).date()
            return ExtractedTimeInfo(
                raw_expression=raw,
                normalized_iso=target_date.isoformat(),
                timezone=timezone_name,
                is_ambiguous=True,
                ambiguity_note=f"Resolved to previous {day_name.title()}.",
            )

    # 6. "next week" / "agle hafte" — coarse/ambiguous, do NOT invent a specific day
    if "next week" in lower or "agle hafte" in lower:
        return ExtractedTimeInfo(
            raw_expression=raw,
            normalized_iso=None,
            timezone=timezone_name,
            is_ambiguous=True,
            ambiguity_note="Coarse timeframe ('next week'); exact day and time require clarification.",
        )

    return ExtractedTimeInfo(
        raw_expression=raw,
        normalized_iso=None,
        timezone=timezone_name,
        is_ambiguous=True,
        ambiguity_note="Could not deterministically resolve time expression.",
    )


def _extract_clock_time(lower: str) -> tuple[int, int] | None:
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|baje)?\b", lower)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    meridiem = m.group(3)
    if hour > 23 or minute > 59:
        return None
    if meridiem == "pm" and hour < 12:
        hour += 12
    elif meridiem == "am" and hour == 12:
        hour = 0
    return hour, minute
