import prometheus_client

factory_requests = prometheus_client.Counter(
    "factory_requests",
    "Requests sent to the factory runner, by operation and outcome",
    namespace="facilitator",
    labelnames=["operation", "outcome"],
)

factory_request_duration = prometheus_client.Histogram(
    "factory_request_duration",
    "Time the factory runner took to answer a request, including failed requests",
    namespace="facilitator",
    unit="seconds",
    labelnames=["operation"],
    buckets=[0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 180, 240],
)
