"""The runner's log: one JSON object per line on stdout."""

import json


def log(event: str, **fields: object) -> None:
    """Write one event with its fields."""
    print(json.dumps({"event": event, **fields}), flush=True)
