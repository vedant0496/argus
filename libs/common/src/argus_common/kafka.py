import asyncio
from collections.abc import Awaitable, Iterable
from typing import Any, Protocol

from aiokafka import AIOKafkaProducer
from pydantic import BaseModel

from argus_common.logging import get_logger
from argus_common.messaging import encode
from argus_common.topics import Topic

log = get_logger(__name__)


class PublishError(RuntimeError):
    def __init__(self, acked: int, failed: int, cause: BaseException) -> None:
        super().__init__(f"{failed} of {acked + failed} messages failed to publish: {cause!r}")
        self.acked = acked
        self.failed = failed


class _Producer(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def send(
        self, topic: str, value: bytes | None = None, key: bytes | None = None
    ) -> Awaitable[Any]: ...


class KafkaPublisher:
    """Batching, idempotent Kafka producer.

    `send()` only enqueues into aiokafka's per-partition accumulator, so a whole request
    batch is enqueued first and then awaited together. That lets the client coalesce
    messages into few large, compressed produce requests.
    """

    def __init__(
        self,
        bootstrap_servers: str,
        client_id: str,
        *,
        linger_ms: int = 5,
        producer: _Producer | None = None,
    ) -> None:
        if producer is None:
            producer = AIOKafkaProducer(
                bootstrap_servers=bootstrap_servers,
                client_id=client_id,
                acks="all",
                enable_idempotence=True,
                compression_type="zstd",
                linger_ms=linger_ms,
                max_batch_size=256 * 1024,
            )
        self._producer = producer

    async def start(self) -> None:
        await self._producer.start()

    async def stop(self) -> None:
        await self._producer.stop()

    async def publish_batch(
        self, topic: Topic, items: Iterable[tuple[str | None, BaseModel]]
    ) -> int:
        deliveries = [
            await self._producer.send(topic, value=encode(model), key=key.encode() if key else None)
            for key, model in items
        ]
        results = await asyncio.gather(*deliveries, return_exceptions=True)
        errors = [r for r in results if isinstance(r, BaseException)]
        if errors:
            log.error(
                "kafka.publish_failed", topic=topic, failed=len(errors), error=repr(errors[0])
            )
            raise PublishError(
                acked=len(results) - len(errors), failed=len(errors), cause=errors[0]
            )
        return len(results)
