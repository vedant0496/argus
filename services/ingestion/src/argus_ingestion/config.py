from typing import Literal, Self

from pydantic import Field, model_validator

from argus_common.config import ServiceSettings


class Settings(ServiceSettings):
    service_name: str = "ingestion"
    http_port: int = 8001

    broker: Literal["kafka", "memory"] = "kafka"
    rate_limiter: Literal["redis", "memory"] = "redis"

    api_keys: dict[str, str] = Field(
        default_factory=dict,
        description="sha256(api key) -> tenant id. Supplied as JSON via ARGUS_API_KEYS.",
    )

    max_batch_size: int = Field(default=5_000, ge=1)
    max_body_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)
    rate_limit_per_second: float = Field(default=20_000, gt=0)
    rate_limit_burst: int = Field(default=50_000, ge=1)

    @model_validator(mode="after")
    def _burst_fits_a_full_batch(self) -> Self:
        if self.rate_limit_burst < self.max_batch_size:
            raise ValueError(
                "rate_limit_burst must be >= max_batch_size or full batches never pass"
            )
        return self
