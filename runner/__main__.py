"""Start the runner: `python3 -m runner` from the repository root, configured by RUNNER_* variables."""

import os
import signal
import subprocess
import sys
import threading

from .app import Runner, RunnerBusy
from .log import log
from .sandbox import DockerError
from .settings import Settings


def main() -> int:
    """Run the runner until SIGTERM or SIGINT; returns the exit status."""
    try:
        settings = Settings.from_env()
    except (KeyError, ValueError) as error:
        print(f"Set RUNNER_IMAGE and check the RUNNER_* numbers: {error}", file=sys.stderr)
        return 2
    # Temporary, to match our demo miners: their factories run on a Claude subscription token, which the
    # runner's inference proxy holds.
    if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        print("Set CLAUDE_CODE_OAUTH_TOKEN (see claude setup-token)", file=sys.stderr)
        return 2
    runner = Runner(settings)
    try:
        # The port first, so a runner that cannot listen never touches Docker.
        server = runner.serve(settings.host, settings.port)
    except OSError as error:
        print(error, file=sys.stderr)
        return 1
    try:
        runner.start()
    except (RunnerBusy, DockerError, OSError, subprocess.TimeoutExpired) as error:
        print(error, file=sys.stderr)
        server.server_close()
        return 1

    def shut_down(_number: int, _frame: object) -> None:
        # shutdown() waits for serve_forever(), which runs in this thread, so it is called from another.
        threading.Thread(target=server.shutdown).start()

    signal.signal(signal.SIGTERM, shut_down)
    signal.signal(signal.SIGINT, shut_down)
    log("runner_listening", host=settings.host, port=server.server_address[1])
    try:
        server.serve_forever()
    finally:
        server.server_close()
        runner.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
