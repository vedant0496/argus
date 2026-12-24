import pytest
from pydantic import ValidationError

from argus_ingestion.config import Settings


def test_burst_must_fit_a_full_batch() -> None:
    with pytest.raises(ValidationError, match="rate_limit_burst"):
        Settings(max_batch_size=1_000, rate_limit_burst=999)


def test_api_keys_are_read_from_json_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGUS_API_KEYS", '{"abc123": "acme"}')
    assert Settings().api_keys == {"abc123": "acme"}
