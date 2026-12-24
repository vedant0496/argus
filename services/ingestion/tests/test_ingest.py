import json
from collections.abc import Iterator
from typing import Any

from fastapi.testclient import TestClient

from argus_common.kafka import PublishError
from argus_common.messaging import InMemoryBroker
from argus_common.topics import Topic
from argus_ingestion.app import create_app
from argus_ingestion.config import Settings
from argus_ingestion.ratelimit import InMemoryTokenBucket

from .conftest import API_KEY


def metric(value: float = 1.0, **overrides: Any) -> dict[str, Any]:
    return {
        "name": "cpu.utilization",
        "value": value,
        "timestamp": "2026-11-17T10:00:00Z",
        "labels": {"core": "0"},
        "resource": {"service": "edge-router", "host": "pe-01"},
        **overrides,
    }


def test_accepts_metrics_and_keys_them_by_series(
    client: TestClient, broker: InMemoryBroker
) -> None:
    response = client.post("/v1/metrics", json={"items": [metric(1), metric(2)]})

    assert response.status_code == 202
    assert response.json() == {"accepted": 2, "rejected": 0, "errors": []}
    messages = broker.messages(Topic.METRICS)
    assert len(messages) == 2
    assert messages[0].key == b"acme|edge-router|pe-01|cpu.utilization|core=0"


def test_tenant_comes_from_api_key_not_payload(client: TestClient, broker: InMemoryBroker) -> None:
    client.post("/v1/metrics", json={"items": [metric(tenant_id="someone-else")]})

    [message] = broker.messages(Topic.METRICS)
    assert json.loads(message.value)["tenant_id"] == "acme"


def test_reports_partial_failures_by_index(client: TestClient, broker: InMemoryBroker) -> None:
    items = [metric(), metric(value="NaN"), metric(), metric(timestamp="yesterday")]

    response = client.post("/v1/metrics", json={"items": items})

    body = response.json()
    assert response.status_code == 202
    assert (body["accepted"], body["rejected"]) == (2, 2)
    assert [e["index"] for e in body["errors"]] == [1, 3]
    assert len(broker.messages(Topic.METRICS)) == 2


def test_rejects_batch_with_no_valid_items(client: TestClient, broker: InMemoryBroker) -> None:
    response = client.post("/v1/metrics", json={"items": [metric(name="")]})

    assert response.status_code == 422
    assert response.json()["detail"]["rejected"] == 1
    assert broker.messages(Topic.METRICS) == []


def test_rejects_batch_over_item_limit(client: TestClient) -> None:
    response = client.post("/v1/metrics", json={"items": [metric()] * 101})
    assert response.status_code == 413


def test_rejects_body_over_byte_limit(settings: Settings) -> None:
    small = settings.model_copy(update={"max_body_bytes": 1024})
    body = json.dumps({"items": [metric()] * 20}).encode()

    def chunked() -> Iterator[bytes]:
        yield from (body[i : i + 256] for i in range(0, len(body), 256))

    with TestClient(create_app(small), headers={"X-API-Key": API_KEY}) as test_client:
        declared = test_client.post("/v1/metrics", content=body)
        streamed = test_client.post("/v1/metrics", content=chunked())

    assert declared.status_code == 413
    assert streamed.status_code == 413


def test_routes_logs_and_events_to_their_topics(client: TestClient, broker: InMemoryBroker) -> None:
    resource = {"service": "checkout"}
    log = {"timestamp": "2026-11-17T10:00:00Z", "body": "timeout", "resource": resource}
    event = {
        "timestamp": "2026-11-17T10:00:00Z",
        "type": "deployment",
        "title": "checkout v2.3.1",
        "resource": resource,
    }

    assert client.post("/v1/logs", json={"items": [log]}).status_code == 202
    assert client.post("/v1/events", json={"items": [event]}).status_code == 202
    assert broker.messages(Topic.LOGS)[0].key == b"acme|checkout"
    assert broker.messages(Topic.EVENTS)[0].key == b"acme|checkout"


def test_throttles_when_tenant_budget_is_spent(settings: Settings) -> None:
    limiter = InMemoryTokenBucket(rate=0.001, capacity=3)
    app = create_app(settings, publisher=InMemoryBroker(), rate_limiter=limiter)
    with TestClient(app, headers={"X-API-Key": API_KEY}) as test_client:
        first = test_client.post("/v1/metrics", json={"items": [metric()] * 3})
        second = test_client.post("/v1/metrics", json={"items": [metric()]})

    assert first.status_code == 202
    assert first.headers["X-RateLimit-Remaining"] == "0"
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1


class FailingPublisher(InMemoryBroker):
    async def publish_batch(self, topic: Topic, items: Any) -> int:
        raise PublishError(acked=0, failed=1, cause=ConnectionError("down"))


def test_returns_503_when_stream_is_unavailable(settings: Settings) -> None:
    app = create_app(settings, publisher=FailingPublisher())
    with TestClient(app, headers={"X-API-Key": API_KEY}) as test_client:
        response = test_client.post("/v1/metrics", json={"items": [metric()]})
        exposition = test_client.get("/metrics/").text

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "1"
    assert 'argus_ingest_items_total{outcome="failed",signal="metrics"}' in exposition


def test_requires_an_api_key(settings: Settings) -> None:
    with TestClient(create_app(settings)) as anonymous:
        response = anonymous.post("/v1/metrics", json={"items": [metric()]})
    assert response.status_code == 401


def test_exposes_ingest_counters(client: TestClient) -> None:
    client.post("/v1/metrics", json={"items": [metric(), metric(name="")]})

    response = client.get("/metrics/")

    assert response.status_code == 200
    assert 'argus_ingest_items_total{outcome="accepted",signal="metrics"}' in response.text
    assert 'argus_ingest_items_total{outcome="rejected",signal="metrics"}' in response.text
    assert "argus_ingest_publish_seconds_bucket" in response.text
