import prometheus_client

interview_replies = prometheus_client.Counter(
    "interview_replies",
    "Outcomes of requested factory interview turns: the reply kind, a failure, or a dropped stale reply",
    namespace="facilitator",
    labelnames=["outcome"],
)
