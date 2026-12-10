#!/usr/bin/env bash
# Install one explicitly selected miner release and its cron entry as the non-root Docker operator.
set -euo pipefail
INSTALLER_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec /usr/bin/python3.14 -I "$INSTALLER_ROOT/release.py" miner-install "$@"
