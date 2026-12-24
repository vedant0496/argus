from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from argus_ingestion.auth import Principal, authenticate
from argus_ingestion.config import Settings
from argus_ingestion.keys import hash_key

KEY = "argus_secret"


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.state.settings = Settings(api_keys={hash_key(KEY): "acme"})

    @app.get("/whoami")
    async def whoami(principal: Annotated[Principal, Depends(authenticate)]) -> dict[str, str]:
        return {"tenant": principal.tenant_id, "key_id": principal.key_id}

    return TestClient(app)


@pytest.mark.parametrize(
    "headers",
    [{"Authorization": f"Bearer {KEY}"}, {"X-API-Key": KEY}],
    ids=["bearer", "x-api-key"],
)
def test_resolves_tenant_from_key(client: TestClient, headers: dict[str, str]) -> None:
    response = client.get("/whoami", headers=headers)

    assert response.status_code == 200
    assert response.json() == {"tenant": "acme", "key_id": hash_key(KEY)[:12]}


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong"}, {"X-API-Key": "wrong"}],
    ids=["missing", "bad-bearer", "bad-header"],
)
def test_rejects_missing_or_unknown_keys(client: TestClient, headers: dict[str, str]) -> None:
    response = client.get("/whoami", headers=headers)

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
