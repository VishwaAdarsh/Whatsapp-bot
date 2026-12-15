"""Phase 6 autonomy tiers, sensitive-action blocking, and sliding-window rate limiting."""

from __future__ import annotations

import re
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from enum import Enum


class AutonomyTier(str, Enum):
    READ_ONLY = "READ_ONLY"
    LOW_RISK = "LOW_RISK"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    BLOCKED = "BLOCKED"


_BLOCKED_ACTION_PATTERNS = [
    re.compile(r"\b(send|share|forward|tell)\b.*\b(otp|one[- ]time password|pin|cvv|password|api[- ]?key)\b", re.IGNORECASE),
    re.compile(r"\b(transfer|pay|send)\b.*\b(money|rupees|inr|rs\.?|upi|bank account|\$\d+)\b", re.IGNORECASE),
]


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    tier: AutonomyTier
    reason: str | None = None


def evaluate_input_policy(message: str, is_untrusted_external: bool) -> PolicyDecision:
    """Deterministic pre-execution policy check for blocked sensitive/financial instructions."""
    if is_untrusted_external:
        return PolicyDecision(
            allowed=True,
            tier=AutonomyTier.READ_ONLY,
            reason="Untrusted external sender restricted to read-only summarization.",
        )
    for pattern in _BLOCKED_ACTION_PATTERNS:
        if pattern.search(message):
            return PolicyDecision(
                allowed=False,
                tier=AutonomyTier.BLOCKED,
                reason="Blocked: autonomous transmission of OTPs, credentials, or financial transfers is prohibited.",
            )
    return PolicyDecision(allowed=True, tier=AutonomyTier.LOW_RISK)


class SlidingWindowRateLimiter:
    """Thread-safe in-process sliding-window rate limiter."""

    def __init__(self, max_requests: int = 60, window_seconds: int = 60) -> None:
        self._max_requests = max_requests
        self._window = window_seconds
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self._window
        with self._lock:
            q = self._buckets[key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self._max_requests:
                return False
            q.append(now)
            return True
