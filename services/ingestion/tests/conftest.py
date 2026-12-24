from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from argus_common.messaging import InMemoryBroker
from argus_ingestion.app import create_app
from argus_ingestion.config import Settings
from argus_ingestion.keys import hash_key

API_KEY = "argus_test-key"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        broker="memory",
        rate_limiter="memory",
        api_keys={hash_key(API_KEY): "acme"},
        max_batch_size=100,
        rate_limit_burst=1_000,
    )


@pytest.fixture
def broker() -> InMemoryBroker:
    return InMemoryBroker()


@pytest.fixture
def client(settings: Settings, broker: InMemoryBroker) -> Iterator[TestClient]:
    app = create_app(settings, publisher=broker)
    with TestClient(app, headers={"Authorization": f"Bearer {API_KEY}"}) as test_client:
        yield test_client
