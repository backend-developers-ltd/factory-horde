#!/usr/bin/env bash
# Serialized miner release update: the Compose file and miner image of the followed deploy-miner-* branch.
set -euo pipefail
INSTALLER_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec /usr/bin/python3.14 -I "$INSTALLER_ROOT/release.py" miner-update "$@"
