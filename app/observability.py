"""Structured trace IDs, privacy-safe identifier masking, and bounded in-process metrics."""

from __future__ import annotations

import hashlib
import threading
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Any


def new_trace_id() -> str:
    """Return a compact, unique trace identifier for end-to-end event correlation."""
    return f"tr-{uuid.uuid4().hex[:16]}"


def mask_identifier(value: str | None) -> str | None:
    """Hash a phone number or conversation identifier to a non-reversible short token for logs."""
    if not value:
        return None
    digest = hashlib.sha256(value.strip().encode("utf-8")).hexdigest()[:10]
    return f"id:{digest}"


@dataclass
class TimingStat:
    count: int = 0
    sum_seconds: float = 0.0
    max_seconds: float = 0.0
    last_seconds: float = 0.0

    def observe(self, duration_seconds: float) -> None:
        val = max(0.0, float(duration_seconds))
        self.count += 1
        self.sum_seconds += val
        self.max_seconds = max(self.max_seconds, val)
        self.last_seconds = val

    def to_dict(self) -> dict[str, float | int]:
        avg = round(self.sum_seconds / self.count, 4) if self.count else 0.0
        return {
            "count": self.count,
            "avg_seconds": avg,
            "max_seconds": round(self.max_seconds, 4),
            "last_seconds": round(self.last_seconds, 4),
        }


_ALLOWED_LABEL_KEYS = frozenset({"status", "reason_code", "provider", "operation", "stage"})


class MetricsRegistry:
    """Thread-safe counters and duration summaries with strictly bounded labels."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], int] = defaultdict(int)
        self._timings: dict[tuple[str, tuple[tuple[str, str], ...]], TimingStat] = {}

    @staticmethod
    def _sanitize_labels(labels: dict[str, str | None]) -> tuple[tuple[str, str], ...]:
        cleaned: list[tuple[str, str]] = []
        for k in sorted(labels):
            if k in _ALLOWED_LABEL_KEYS and labels[k] is not None:
                cleaned.append((k, str(labels[k])[:64]))
        return tuple(cleaned)

    def inc(self, name: str, amount: int = 1, **labels: str | None) -> None:
        key = (name, self._sanitize_labels(labels))
        with self._lock:
            self._counters[key] += amount

    def observe_duration(self, name: str, duration_seconds: float, **labels: str | None) -> None:
        key = (name, self._sanitize_labels(labels))
        with self._lock:
            stat = self._timings.get(key)
            if stat is None:
                stat = TimingStat()
                self._timings[key] = stat
            stat.observe(duration_seconds)

    def get_counter(self, name: str, **labels: str | None) -> int:
        target = self._sanitize_labels(labels)
        with self._lock:
            if target:
                return self._counters.get((name, target), 0)
            return sum(v for (cname, _), v in self._counters.items() if cname == name)

    def snapshot(self, pending_replies_count: int = 0) -> dict[str, Any]:
        with self._lock:
            counters_out: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for (cname, lbls), val in sorted(self._counters.items()):
                counters_out[cname].append({"labels": dict(lbls), "value": val})

            timings_out: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for (tname, lbls), stat in sorted(self._timings.items()):
                timings_out[tname].append({"labels": dict(lbls), **stat.to_dict()})

            return {
                "counters": dict(counters_out),
                "timings": dict(timings_out),
                "gauges": {"pending_replies_count": pending_replies_count},
            }

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._timings.clear()


metrics = MetricsRegistry()
