import asyncio
from collections.abc import AsyncIterator, Callable

import fakeredis
import pytest

from argus_ingestion.ratelimit import (
    Decision,
    InMemoryTokenBucket,
    RateLimiter,
    RedisTokenBucket,
    retry_after_header,
)

RATE = 1_000.0
CAPACITY = 10

LimiterFactory = Callable[[float, int], RateLimiter]


@pytest.fixture(params=["memory", "redis"])
async def make_limiter(request: pytest.FixtureRequest) -> AsyncIterator[LimiterFactory]:
    created: list[RateLimiter] = []

    def factory(rate: float = RATE, capacity: int = CAPACITY) -> RateLimiter:
        limiter: RateLimiter = (
            InMemoryTokenBucket(rate, capacity)
            if request.param == "memory"
            else RedisTokenBucket(fakeredis.FakeAsyncRedis(), rate, capacity)
        )
        created.append(limiter)
        return limiter

    yield factory
    for limiter in created:
        await limiter.close()


async def test_allows_up_to_capacity_then_throttles(make_limiter: LimiterFactory) -> None:
    limiter = make_limiter(RATE, CAPACITY)
    first = await limiter.acquire("acme", CAPACITY)
    second = await limiter.acquire("acme", 5)

    assert first.allowed
    assert not second.allowed
    assert second.retry_after > 0


async def test_buckets_are_isolated_per_tenant(make_limiter: LimiterFactory) -> None:
    limiter = make_limiter(RATE, CAPACITY)
    await limiter.acquire("acme", CAPACITY)
    assert (await limiter.acquire("globex", CAPACITY)).allowed


async def test_refills_over_time(make_limiter: LimiterFactory) -> None:
    limiter = make_limiter(RATE, CAPACITY)
    await limiter.acquire("acme", CAPACITY)
    await asyncio.sleep(CAPACITY / RATE * 2)
    assert (await limiter.acquire("acme", CAPACITY)).allowed


async def test_concurrent_requests_never_overspend(make_limiter: LimiterFactory) -> None:
    limiter = make_limiter(0.001, CAPACITY)
    decisions = await asyncio.gather(*(limiter.acquire("acme", 1) for _ in range(50)))
    assert sum(d.allowed for d in decisions) == CAPACITY


async def test_retry_after_is_time_until_enough_tokens() -> None:
    now = [0.0]
    limiter = InMemoryTokenBucket(rate=10, capacity=100, clock=lambda: now[0])
    await limiter.acquire("acme", 100)

    now[0] = 2.0
    decision = await limiter.acquire("acme", 50)

    assert not decision.allowed
    assert decision.remaining == pytest.approx(20)
    assert decision.retry_after == pytest.approx(3)


@pytest.mark.parametrize(("seconds", "header"), [(0.0, "1"), (0.2, "1"), (2.1, "3")])
def test_retry_after_header_rounds_up_to_whole_seconds(seconds: float, header: str) -> None:
    assert retry_after_header(Decision(False, 0, seconds)) == header
