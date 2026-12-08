import prometheus_client

chain_syncs = prometheus_client.Counter(
    "chain_syncs",
    "Syncs with the chain, by outcome: the factory in use changed or not, or the chain or the runner failed",
    namespace="facilitator",
    labelnames=["outcome"],
)

chain_read_duration = prometheus_client.Histogram(
    "chain_read_duration",
    "Time one read of the chain through Pylon took, including failed reads",
    namespace="facilitator",
    unit="seconds",
    buckets=[0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20],
)
