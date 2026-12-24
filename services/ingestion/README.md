# Ingestion gateway

Authenticated, rate-limited batch intake for telemetry. Every accepted item is validated against the canonical schema in `argus_common.schemas` and published to its topic.

| Endpoint | Topic | Partition key |
|---|---|---|
| `POST /v1/metrics` | `telemetry.metrics.v1` | series (tenant, service, host, name, labels) |
| `POST /v1/logs` | `telemetry.logs.v1` | tenant + service |
| `POST /v1/events` | `telemetry.events.v1` | tenant + service |
| `GET /metrics` | | Prometheus exposition |

## Issuing a key

```bash
uv run argus-ingestion-keys acme
# API key (shown once): argus_...
# ARGUS_API_KEYS entry: {"<sha256>": "acme"}
```

Put the JSON entry in `.env` as `ARGUS_API_KEYS=...`. Only digests are stored.

## Sending data

```bash
curl -X POST localhost:8001/v1/metrics \
  -H "Authorization: Bearer $ARGUS_KEY" \
  -H "Content-Type: application/json" \
  -d '{"items": [{
        "name": "interface.rx_errors",
        "value": 42,
        "timestamp": "2026-11-17T10:00:00Z",
        "labels": {"ifname": "ge-0/0/1"},
        "resource": {"service": "edge-router", "host": "pe-01"}
      }]}'
```

```json
{"accepted": 1, "rejected": 0, "errors": []}
```

## Status codes

| Code | Meaning | Client action |
|---|---|---|
| 202 | Batch accepted. `errors` lists rejected items by index. | Fix and resend only rejected items |
| 401 | Missing or unknown key | |
| 413 | More than `max_batch_size` items or `max_body_bytes` (checked before the body is buffered, including chunked uploads) | Split the batch |
| 422 | No valid items | |
| 429 | Tenant budget exhausted | Wait `Retry-After` seconds |
| 503 | Stream unavailable | Retry the same batch |

## Configuration

| Variable | Default | |
|---|---|---|
| `ARGUS_API_KEYS` | `{}` | JSON map of key digest → tenant |
| `ARGUS_BROKER` | `kafka` | `memory` to run without Kafka |
| `ARGUS_RATE_LIMITER` | `redis` | `memory` for a single local replica |
| `ARGUS_RATE_LIMIT_PER_SECOND` | `20000` | items per second per tenant |
| `ARGUS_RATE_LIMIT_BURST` | `50000` | must be ≥ max batch size |
| `ARGUS_MAX_BATCH_SIZE` | `5000` | |
| `ARGUS_MAX_BODY_BYTES` | `10485760` | 10 MiB |

## Metrics

| Metric | Labels |
|---|---|
| `argus_ingest_items_total` | `signal`, `outcome` = accepted / rejected / throttled / failed |
| `argus_ingest_publish_seconds` | `signal` |

## Load testing

```bash
ARGUS_LOAD_API_KEY=argus_... uv run --group loadtest locust \
  -f services/ingestion/loadtest/locustfile.py --host http://localhost:8001 \
  --headless -u 16 -r 16 -t 60s
```

Baselines for a single uvicorn worker on a laptop (1,000-point batches, 16 users, `make infra` for Redpanda and Redis):

| Broker | Rate limiter | Points/s | Failures | p50 / p99 |
|---|---|---|---|---|
| Redpanda (single node) | Redis | **~51.6k** | 0 | 300 / 420 ms |
| in-memory | in-memory | ~119k | 0 | 93 / 360 ms |

The target is 20k points/s per replica. With Kafka, publishing takes about half of each request (mean 160 ms per 1,000-point batch, from `argus_ingest_publish_seconds`), so it's the first place to look when optimising. The in-memory row measures the gateway's own work: auth, rate limiting, validation and serialisation.
