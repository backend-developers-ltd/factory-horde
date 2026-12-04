"""A clock for tests that moves only when something sleeps on it or the test advances it."""

import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta


@dataclass
class ManualClock:
    """Shared by an `HttpFactoryContact` and a `FakeRunner`, it lets a test wait out turns without waiting.

    `sleeps` records every sleep, in seconds.
    """

    start: datetime
    elapsed: timedelta = timedelta(0)
    sleeps: list[float] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def monotonic(self) -> float:
        with self._lock:
            return self.elapsed.total_seconds()

    def now(self) -> datetime:
        with self._lock:
            return self.start + self.elapsed

    def sleep(self, seconds: float) -> None:
        with self._lock:
            self.sleeps.append(seconds)
            self.elapsed += timedelta(seconds=seconds)

    def advance(self, duration: timedelta) -> None:
        with self._lock:
            self.elapsed += duration
