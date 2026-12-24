import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    remaining: float
    retry_after: float


class RateLimiter(Protocol):
    async def acquire(self, tenant_id: str, cost: int) -> Decision: ...

    async def close(self) -> None: ...


class InMemoryTokenBucket:
    """Single-process token bucket. Good for local runs and tests, not for multiple replicas."""

    def __init__(
        self, rate: float, capacity: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._rate = rate
        self._capacity = capacity
        self._clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}

    async def acquire(self, tenant_id: str, cost: int) -> Decision:
        now = self._clock()
        tokens, last = self._buckets.get(tenant_id, (float(self._capacity), now))
        tokens = min(self._capacity, tokens + (now - last) * self._rate)
        if tokens >= cost:
            tokens -= cost
            self._buckets[tenant_id] = (tokens, now)
            return Decision(allowed=True, remaining=tokens, retry_after=0.0)
        self._buckets[tenant_id] = (tokens, now)
        return Decision(allowed=False, remaining=tokens, retry_after=(cost - tokens) / self._rate)

    async def close(self) -> None:
        return None


def retry_after_header(decision: Decision) -> str:
    return str(max(1, math.ceil(decision.retry_after)))
