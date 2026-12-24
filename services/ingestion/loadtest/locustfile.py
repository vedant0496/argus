"""Throughput test for the ingestion gateway.

    ARGUS_LOAD_API_KEY=argus_... uv run --group loadtest locust \
        -f services/ingestion/loadtest/locustfile.py --host http://localhost:8001 \
        --headless -u 32 -r 32 -t 60s

Knobs: ARGUS_LOAD_BATCH (points per request, default 1000) and ARGUS_LOAD_SERIES
(distinct series per user, default 500).
"""

import os
import random
from datetime import UTC, datetime
from typing import Any

from locust import FastHttpUser, constant, events, task
from locust.env import Environment

BATCH = int(os.environ.get("ARGUS_LOAD_BATCH", "1000"))
SERIES = int(os.environ.get("ARGUS_LOAD_SERIES", "500"))
API_KEY = os.environ.get("ARGUS_LOAD_API_KEY", "")
METRICS = ("cpu.utilization", "interface.rx_errors", "http.server.latency_p99")


class Producer(FastHttpUser):
    wait_time = constant(0)

    def on_start(self) -> None:
        if not API_KEY:
            raise RuntimeError("Set ARGUS_LOAD_API_KEY")
        self.hosts = [f"node-{random.randrange(1_000_000)}" for _ in range(SERIES)]

    def _batch(self) -> dict[str, Any]:
        now = datetime.now(UTC).isoformat()
        return {
            "items": [
                {
                    "name": random.choice(METRICS),
                    "value": random.gauss(100, 10),
                    "timestamp": now,
                    "labels": {"region": "ap-south-1"},
                    "resource": {"service": "loadgen", "host": random.choice(self.hosts)},
                }
                for _ in range(BATCH)
            ]
        }

    @task
    def send_metrics(self) -> None:
        self.client.post(
            "/v1/metrics",
            json=self._batch(),
            headers={"Authorization": f"Bearer {API_KEY}"},
            name=f"/v1/metrics [{BATCH} points]",
        )


@events.quitting.add_listener
def report_points_per_second(environment: Environment, **_: Any) -> None:
    total = environment.stats.total
    if total.num_requests:
        ok = total.num_requests - total.num_failures
        elapsed = total.last_request_timestamp - total.start_time
        print(f"\nAccepted points/s: {ok * BATCH / elapsed:,.0f} ({BATCH} points per request)")
