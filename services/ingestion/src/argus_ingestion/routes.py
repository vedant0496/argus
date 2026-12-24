from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, ValidationError

from argus_common.schemas import ArgusModel, Event, LogRecord, MetricPoint
from argus_common.topics import Topic
from argus_ingestion.auth import Principal, authenticate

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
    signal: Signal, body: IngestRequest, request: Request, principal: Principal
) -> IngestResponse:
    max_batch_size = request.app.state.settings.max_batch_size
    if len(body.items) > max_batch_size:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE, f"Batch exceeds {max_batch_size} items"
        )

    valid, errors, rejected = _validate(signal, principal.tenant_id, body.items)
    if not valid:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            IngestResponse(accepted=0, rejected=rejected, errors=errors).model_dump(),
        )

    await request.app.state.publisher.publish_batch(
        signal.topic, [(signal.partition_key(m), m) for m in valid]
    )
    return IngestResponse(accepted=len(valid), rejected=rejected, errors=errors)


Authenticated = Annotated[Principal, Depends(authenticate)]
_common: dict[str, Any] = {
    "status_code": status.HTTP_202_ACCEPTED,
    "responses": {
        401: {"description": "Missing or invalid API key"},
        413: {"description": "Batch or body too large"},
        422: {"description": "No valid items in batch"},
    },
}


@router.post("/metrics", **_common)
async def ingest_metrics(
    body: IngestRequest, request: Request, principal: Authenticated
) -> IngestResponse:
    return await _ingest(METRICS, body, request, principal)


@router.post("/logs", **_common)
async def ingest_logs(
    body: IngestRequest, request: Request, principal: Authenticated
) -> IngestResponse:
    return await _ingest(LOGS, body, request, principal)


@router.post("/events", **_common)
async def ingest_events(
    body: IngestRequest, request: Request, principal: Authenticated
) -> IngestResponse:
    return await _ingest(EVENTS, body, request, principal)
