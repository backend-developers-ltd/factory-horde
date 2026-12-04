"""Time as the factory contact sees it; tests replace it with `testing.clock.ManualClock`."""

import time
from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    def monotonic(self) -> float:
        """Seconds from an arbitrary fixed point, for measuring how long something took."""

    def now(self) -> datetime:
        """The current time in UTC, compared with a runner's deadline when its answer has no readable `Date`."""

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def now(self) -> datetime:
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)
