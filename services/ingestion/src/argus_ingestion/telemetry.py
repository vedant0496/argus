from prometheus_client import Counter, Histogram

ITEMS = Counter(
    "argus_ingest_items_total",
    "Telemetry items received, by signal and outcome",
    ["signal", "outcome"],
)
PUBLISH_SECONDS = Histogram(
    "argus_ingest_publish_seconds",
    "Time to publish an accepted batch to the stream",
    ["signal"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
