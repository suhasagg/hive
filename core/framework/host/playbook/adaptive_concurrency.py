"""Opt-in AIMD policy for caller-managed worker admission, without scheduler changes."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Policy:
    minimum: int = 1
    maximum: int = 32
    initial: int = 4
    increase_step: int = 1
    decrease_factor: float = 0.5
    interval: float = 10.0
    cooldown: float = 30.0
    target_error_rate: float = 0.05
    target_p95_ms: float = 5000.0

    def __post_init__(self) -> None:
        if not 1 <= self.minimum <= self.initial <= self.maximum:
            raise ValueError("invalid worker bounds")
        values = (
            self.decrease_factor, self.interval, self.cooldown,
            self.target_error_rate, self.target_p95_ms,
        )
        if not all(math.isfinite(v) for v in values):
            raise ValueError("policy values must be finite")
        if (
            self.increase_step < 1 or not 0 < self.decrease_factor < 1
            or self.interval <= 0 or self.cooldown < 0
            or not 0 <= self.target_error_rate <= 1 or self.target_p95_ms <= 0
        ):
            raise ValueError("invalid adaptive policy")


@dataclass(frozen=True)
class Window:
    """Aggregated observations for one provider over a nonoverlapping window."""

    completed: int
    failures: int
    throttles: int
    p95_ms: float
    queued: int
    retry_after: float = 0.0

    def __post_init__(self) -> None:
        if (
            not 0 <= self.failures <= self.completed
            or not 0 <= self.throttles <= self.completed
            or self.queued < 0 or not math.isfinite(self.p95_ms)
            or self.p95_ms < 0 or not math.isfinite(self.retry_after)
            or self.retry_after < 0
        ):
            raise ValueError("invalid observation window")


@dataclass(frozen=True)
class Decision:
    limit: int
    reason: str
    blocked_until: float


class AdaptiveAdmission:
    """Single-owner per-provider controller; caller supplies monotonic time.

    A lower limit only restricts new admission. Existing workers are never
    cancelled. The caller must also enforce its global hard concurrency cap.
    """

    def __init__(self, policy: Policy) -> None:
        self.policy = policy
        self.limit = policy.initial
        self._last: float | None = None
        self._recover_at = 0.0
        self._blocked_until = 0.0

    def observe(self, window: Window, *, now: float) -> Decision:
        """Consume a complete window; throttle signals are processed immediately."""
        if (
            not math.isfinite(now) or now < 0
            or (self._last is not None and now < self._last)
        ):
            raise ValueError("monotonic timestamp required")
        p = self.policy
        throttled = window.throttles > 0 or window.retry_after > 0
        if not throttled and self._last is not None and now - self._last < p.interval:
            return Decision(self.limit, "interval", self._blocked_until)
        self._last = now
        if window.retry_after:
            until = now + window.retry_after
            if not math.isfinite(until):
                raise ValueError("retry deadline overflow")
            self._blocked_until = max(self._blocked_until, until)
        overloaded = window.completed > 0 and (
            window.failures / window.completed > p.target_error_rate
            or window.p95_ms > p.target_p95_ms
        )
        if throttled or overloaded:
            self.limit = max(p.minimum, math.floor(self.limit * p.decrease_factor))
            self._recover_at = max(self._recover_at, now + p.cooldown, self._blocked_until)
            reason = "throttle" if throttled else "overload"
        elif now < self._recover_at:
            reason = "cooldown"
        elif window.completed and window.queued:
            self.limit = min(p.maximum, self.limit + p.increase_step)
            reason = "healthy_demand"
        else:
            reason = "no_demand_or_samples"
        return Decision(self.limit, reason, self._blocked_until)

    def can_admit(self, *, active: int, now: float) -> bool:
        """Check new admission; reserve slots atomically in the owning scheduler."""
        if active < 0 or not math.isfinite(now) or now < 0:
            raise ValueError("invalid admission input")
        return now >= self._blocked_until and active < self.limit
