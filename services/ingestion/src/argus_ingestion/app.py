from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from prometheus_client import make_asgi_app
from redis.asyncio import Redis

from argus_common.kafka import KafkaPublisher
from argus_common.messaging import InMemoryBroker, Publisher
from argus_ingestion.config import Settings
from argus_ingestion.limits import BodySizeLimitMiddleware
from argus_ingestion.ratelimit import InMemoryTokenBucket, RateLimiter, RedisTokenBucket
from argus_ingestion.routes import router


def _build_publisher(settings: Settings) -> Publisher:
    if settings.broker == "memory":
        return InMemoryBroker()
    return KafkaPublisher(settings.kafka_bootstrap_servers, client_id=settings.service_name)


def _build_rate_limiter(settings: Settings) -> RateLimiter:
    if settings.rate_limiter == "memory":
        return InMemoryTokenBucket(settings.rate_limit_per_second, settings.rate_limit_burst)
    return RedisTokenBucket(
        Redis.from_url(settings.redis_url),
        settings.rate_limit_per_second,
        settings.rate_limit_burst,
    )


def create_app(
    settings: Settings | None = None,
    *,
    publisher: Publisher | None = None,
    rate_limiter: RateLimiter | None = None,
) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.publisher = publisher or _build_publisher(settings)
        app.state.rate_limiter = rate_limiter or _build_rate_limiter(settings)
        await app.state.publisher.start()
        try:
            yield
        finally:
            await app.state.publisher.stop()
            await app.state.rate_limiter.close()

    app = FastAPI(
        title="Argus Ingestion Gateway",
        version="0.1.0",
        description="Authenticated, rate-limited batch intake for metrics, logs and events.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.include_router(router)
    app.mount("/metrics", make_asgi_app())
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_body_bytes)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": settings.service_name}

    return app
