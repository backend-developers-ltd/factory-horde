import prometheus_client

builds_started = prometheus_client.Counter(
    "builds_started",
    "Builds the factory accepted or may have accepted, by payment method",
    namespace="facilitator",
    labelnames=["payment_method"],
)

builds_finished = prometheus_client.Counter(
    "builds_finished",
    "Builds that reached their final state: completed with stored files, failed or cancelled",
    namespace="facilitator",
    labelnames=["status"],
)
