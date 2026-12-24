import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, ValidationError

from argus_common.kafka import PublishError
from argus_common.logging import get_logger
from argus_common.schemas import ArgusModel, Event, LogRecord, MetricPoint
from argus_common.topics import Topic
from argus_ingestion.auth import Principal, authenticate
from argus_ingestion.ratelimit import retry_after_header
from argus_ingestion.telemetry import ITEMS, PUBLISH_SECONDS

log = get_logger(__name__)
router = APIRouter(prefix="/v1", tags=["ingest"])

MAX_REPORTED_ERRORS = 100


@dataclass(frozen=True)
class Signal:
    name: str
    model: type[ArgusModel]
    topic: Topic
    partition_key: Callable[[Any], str]


METRICS = Signal("metrics", MetricPoint, Topic.METRICS, lambda p: p.series_key)
LOGS = Signal("logs", LogRecord, Topic.LOGS, lambda r: f"{r.tenant_id}|{r.resource.service}")
EVENTS = Signal("events", Event, Topic.EVENTS, lambda e: f"{e.tenant_id}|{e.resource.service}")


class IngestRequest(BaseModel):
    # Items are validated one by one so a single bad item doesn't sink the whole batch.
    items: list[dict[str, Any]] = Field(min_length=1)


class ItemError(BaseModel):
    index: int
    message: str


class IngestResponse(BaseModel):
    accepted: int
    rejected: int
    errors: list[ItemError] = Field(
        default_factory=list,
        description=f"First {MAX_REPORTED_ERRORS} validation errors, by item index",
    )


def _validate(
    signal: Signal, tenant_id: str, items: list[dict[str, Any]]
) -> tuple[list[ArgusModel], list[ItemError], int]:
    valid: list[ArgusModel] = []
    errors: list[ItemError] = []
    rejected = 0
    for index, item in enumerate(items):
        try:
            # Tenant always comes from the API key, never from the payload.
            valid.append(signal.model.model_validate({**item, "tenant_id": tenant_id}))
        except ValidationError as exc:
            rejected += 1
            if len(errors) < MAX_REPORTED_ERRORS:
                first = exc.errors()[0]
                location = ".".join(str(part) for part in first["loc"])
                errors.append(ItemError(index=index, message=f"{location}: {first['msg']}"))
    return valid, errors, rejected


async def _ingest(
    signal: Signal,
    body: IngestRequest,
    request: Request,
    response: Response,
    principal: Principal,
) -> IngestResponse:
    state = request.app.state
    if len(body.items) > state.settings.max_batch_size:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"Batch exceeds {state.settings.max_batch_size} items",
        )

    decision = await state.rate_limiter.acquire(principal.tenant_id, len(body.items))
    if not decision.allowed:
        ITEMS.labels(signal.name, "throttled").inc(len(body.items))
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Rate limit exceeded",
            headers={"Retry-After": retry_after_header(decision)},
        )
    response.headers["X-RateLimit-Remaining"] = str(int(decision.remaining))

    valid, errors, rejected = _validate(signal, principal.tenant_id, body.items)
    ITEMS.labels(signal.name, "rejected").inc(rejected)
    if not valid:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            IngestResponse(accepted=0, rejected=rejected, errors=errors).model_dump(),
        )

    started = time.perf_counter()
    try:
        await state.publisher.publish_batch(
            signal.topic, [(signal.partition_key(m), m) for m in valid]
        )
    except PublishError as exc:
        ITEMS.labels(signal.name, "failed").inc(len(valid))
        log.warning("ingest.publish_failed", signal=signal.name, tenant=principal.tenant_id)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Stream unavailable, retry the batch",
            headers={"Retry-After": "1"},
        ) from exc
    finally:
        PUBLISH_SECONDS.labels(signal.name).observe(time.perf_counter() - started)

    ITEMS.labels(signal.name, "accepted").inc(len(valid))
    return IngestResponse(accepted=len(valid), rejected=rejected, errors=errors)


Authenticated = Annotated[Principal, Depends(authenticate)]
_common: dict[str, Any] = {
    "status_code": status.HTTP_202_ACCEPTED,
    "responses": {
        401: {"description": "Missing or invalid API key"},
        413: {"description": "Batch or body too large"},
        422: {"description": "No valid items in batch"},
        429: {"description": "Tenant rate limit exceeded"},
        503: {"description": "Stream unavailable"},
    },
}


@router.post("/metrics", **_common)
async def ingest_metrics(
    body: IngestRequest, request: Request, response: Response, principal: Authenticated
) -> IngestResponse:
    return await _ingest(METRICS, body, request, response, principal)


@router.post("/logs", **_common)
async def ingest_logs(
    body: IngestRequest, request: Request, response: Response, principal: Authenticated
) -> IngestResponse:
    return await _ingest(LOGS, body, request, response, principal)


@router.post("/events", **_common)
async def ingest_events(
    body: IngestRequest, request: Request, response: Response, principal: Authenticated
) -> IngestResponse:
    return await _ingest(EVENTS, body, request, response, principal)
