# Score report v1 fixtures

`round.json` is the body a validator sends for one completed [score report](../../score-report.md): the
[protocol v1](../protocol-v1/README.md) round with four miners. Two were scored, one factory was rejected and one
evaluation was unavailable. The image names and repeated-letter digests are non-pullable placeholders.

`round-ranked.json` is the same round after the two scored miners were compared head to head: each also has its
`points` and `build_seconds`.

`validator/tests/test_score_report.py` builds these exact bodies from round records, and the facilitator's
`subnet/tests/test_reports.py` ingests `round.json` unchanged.
