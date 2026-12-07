"""The runner's settings, read from the RUNNER_* environment variables."""

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from .sandbox import PROXY_REMOVAL_SECONDS

DEFAULT_DATA = Path(__file__).resolve().parent / "data"


@dataclass(frozen=True)
class Settings:
    """Where the runner keeps its data, which image it runs, where it listens and its limits."""

    image: str
    data: Path
    miner_hotkey: str | None = None
    host: str = "127.0.0.1"
    port: int = 8080
    turn_seconds: float = 180
    build_seconds: float = 3600
    max_builds: int = 2
    # Not read from the environment: the pause between attempts to remove a build's proxy.
    proxy_removal_seconds: float = PROXY_REMOVAL_SECONDS

    @property
    def owner(self) -> str:
        """Names this runner's Docker objects. One data folder holds one runner, so it identifies it."""
        return hashlib.sha256(str(self.data).encode("utf-8")).hexdigest()[:12]

    @classmethod
    def from_env(cls) -> Settings:
        """Read the RUNNER_* variables.

        Raises:
            KeyError: RUNNER_IMAGE is missing.
            ValueError: A number is malformed.
        """
        env = os.environ
        return cls(
            image=env["RUNNER_IMAGE"],
            data=Path(env.get("RUNNER_DATA", DEFAULT_DATA)).resolve(),
            miner_hotkey=env.get("RUNNER_MINER_HOTKEY") or None,
            host=env.get("RUNNER_HOST", "127.0.0.1"),
            port=int(env.get("RUNNER_PORT", "8080")),
            turn_seconds=float(env.get("RUNNER_TURN_SECONDS", "180")),
            build_seconds=float(env.get("RUNNER_BUILD_SECONDS", "3600")),
            max_builds=int(env.get("RUNNER_MAX_BUILDS", "2")),
        )
