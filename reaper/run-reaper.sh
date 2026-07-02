#!/usr/bin/env bash
# Cron entrypoint for the colony reaper. Runs one sweep and exits.
# Wired into OpenClaw as an isolated agentTurn cron that execs this script via bash.
#
# Tunables (override in the environment if needed):
#   COLONY_LEASE_TTL_SEC (default 900)  COLONY_MAX_ATTEMPTS (default 3)
#   COLONY_WS_PREFIX (default colony-)  AGENTRQ_ROOT_TOKEN_FILE (default in-repo default)
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$(command -v python3 || echo /usr/bin/python3)"
exec "$PY" "$DIR/reaper.py" --once
