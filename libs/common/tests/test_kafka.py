import asyncio
from typing import Any

import pytest

from argus_common.kafka import KafkaPublisher, PublishError
from argus_common.schemas import Resource
from argus_common.schemas.telemetry import Event, EventType
from argus_common.topics import Topic


class FakeProducer:
    def __init__(self, fail_on: set[int] | None = None) -> None:
        self.fail_on = fail_on or set()
        self.sent: list[tuple[str, bytes | None, bytes | None]] = []

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def send(self, topic: str, value: bytes | None = None, key: bytes | None = None) -> Any:
        index = len(self.sent)
        self.sent.append((topic, key, value))
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        if index in self.fail_on:
            future.set_exception(ConnectionError("broker unavailable"))
        else:
            future.set_result(None)
        return future


def event(title: str) -> Event:
    return Event(
        tenant_id="acme",
        timestamp="2026-11-17T10:00:00Z",  # type: ignore[arg-type]
        type=EventType.CONFIG_CHANGE,
        title=title,
        resource=Resource(service="edge-router"),
    )


async def test_publishes_whole_batch_with_keys() -> None:
    producer = FakeProducer()
    publisher = KafkaPublisher("unused:9092", "test", producer=producer)

    acked = await publisher.publish_batch(Topic.EVENTS, [("a", event("one")), (None, event("two"))])

    assert acked == 2
    assert [(t, k) for t, k, _ in producer.sent] == [(Topic.EVENTS, b"a"), (Topic.EVENTS, None)]


async def test_reports_partial_delivery_failure() -> None:
    publisher = KafkaPublisher("unused:9092", "test", producer=FakeProducer(fail_on={1}))

    with pytest.raises(PublishError) as exc_info:
        await publisher.publish_batch(Topic.EVENTS, [(None, event(str(i))) for i in range(3)])

    assert (exc_info.value.acked, exc_info.value.failed) == (2, 1)
