import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from redis.asyncio import Redis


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


# Refill and spend happen in one script so concurrent replicas can't double-spend.
# Redis server time is used so replica clock skew doesn't matter.
_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local rate = tonumber(ARGV[1])
local capacity = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])

local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000

local state = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1]) or capacity
local ts = tonumber(state[2]) or now
tokens = math.min(capacity, tokens + math.max(0, now - ts) * rate)

local allowed = 0
local retry_after = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  retry_after = (cost - tokens) / rate
end

redis.call('HSET', key, 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', key, math.ceil(capacity / rate) + 1)
return {allowed, tostring(tokens), tostring(retry_after)}
"""


class RedisTokenBucket:
    def __init__(self, redis: Redis, rate: float, capacity: int, prefix: str = "rl:ingest") -> None:
        self._redis = redis
        self._rate = rate
        self._capacity = capacity
        self._prefix = prefix
        self._script = redis.register_script(_TOKEN_BUCKET_LUA)

    async def acquire(self, tenant_id: str, cost: int) -> Decision:
        allowed, remaining, retry_after = await self._script(
            keys=[f"{self._prefix}:{tenant_id}"], args=[self._rate, self._capacity, cost]
        )
        return Decision(
            allowed=bool(allowed), remaining=float(remaining), retry_after=float(retry_after)
        )

    async def close(self) -> None:
        await self._redis.aclose()


def retry_after_header(decision: Decision) -> str:
    return str(max(1, math.ceil(decision.retry_after)))
