#!/usr/bin/env bash
# e2e-durability.sh — the real end-to-end proof that the colony survives a dead worker.
#
# Story under test (the whole point of the thing):
#   1. dispatch 2 tasks
#   2. worker A claims task-1, then DIES holding it -> task-1 stuck `ongoing`
#   3. reaper sees the stale lease and requeues it -> `notstarted`
#   4. worker B claims the requeued task AND task-2 -> both `completed`
#   => a task that FAILED (worker died) EVENTUALLY PASSES (another worker finishes it),
#      with zero human intervention and zero lost work.
#
# Uses a short lease TTL + isolated reaper state so it runs in ~30s, not 15min.
set -euo pipefail
cd "$(dirname "$0")/.."

export AGENTRQ_BASE_URL="${AGENTRQ_BASE_URL:-http://localhost:2026/api/v1}"
export AGENTRQ_ROOT_TOKEN_FILE="${AGENTRQ_ROOT_TOKEN_FILE:-$HOME/code/agentrq/agentrq/.root-token.txt}"
export COLONY_WS_PREFIX="colony-"
LEASE_TTL=8                                   # a claimed task older than this = "dead worker"
STATE_FILE="$(mktemp -t colony-reaper-XXXX.json)"
trap 'rm -f "$STATE_FILE"' EXIT

C="python3 colony.py"
R="python3 reaper/reaper.py"
say() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
count() { python3 -c "import json,sys;d=json.load(sys.stdin);print(d.get('$1',0))"; }

say "1. dispatch 2 tasks"
DISP="$($C dispatch --job e2e --demo 2)"
WS="$(printf '%s' "$DISP" | python3 -c 'import json,sys;print(json.load(sys.stdin)["workspace"])')"
echo "workspace=$WS"

say "2. worker A claims one task, then DIES holding it"
# work-sim with --die-after-claim 1: claims task-1 -> ongoing, then exits(1) still holding it.
set +e
$C work-sim --workspace "$WS" --worker A --die-after-claim 1 --work-seconds 60 --max-idle 1
echo "   (worker A exited $? — expected 1, died holding the task)"
set -e

ST="$($C status --workspace "$WS")"; echo "status: $ST"
ONGOING="$(printf '%s' "$ST" | count ongoing)"
[ "$ONGOING" = "1" ] || { echo "FAIL: expected 1 ongoing (stuck) task, got $ONGOING"; exit 1; }
echo "   ✓ 1 task stuck 'ongoing' — the failure a naive queue would leak forever"

say "3. wait for the lease to go stale, then run the reaper once"
sleep "$((LEASE_TTL + 2))"
COLONY_LEASE_TTL_SEC="$LEASE_TTL" COLONY_STATE_FILE="$STATE_FILE" COLONY_MAX_ATTEMPTS=3 \
  $R --once
ST="$($C status --workspace "$WS")"; echo "status: $ST"
NOTSTARTED="$(printf '%s' "$ST" | count notstarted)"
[ "$(printf '%s' "$ST" | count ongoing)" = "0" ] || { echo "FAIL: reaper left a task ongoing"; exit 1; }
[ "$NOTSTARTED" = "2" ] || { echo "FAIL: expected 2 notstarted after requeue, got $NOTSTARTED"; exit 1; }
echo "   ✓ reaper requeued the dead task — 2 notstarted, 0 ongoing"

say "4. a fresh worker B drains the queue"
$C work-sim --workspace "$WS" --worker B --work-seconds 2 --max-idle 2
ST="$($C status --workspace "$WS")"; echo "status: $ST"
COMPLETED="$(printf '%s' "$ST" | count completed)"
[ "$COMPLETED" = "2" ] || { echo "FAIL: expected 2 completed, got $COMPLETED"; exit 1; }

say "PASS — dead worker's task was recovered and completed. 0 lost, 0 human touches."
