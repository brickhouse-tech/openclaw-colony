#!/usr/bin/env bash
# End-to-end proof that real work flows through the colony with ZERO loss even when a
# worker dies mid-task. Uses deterministic sim workers so it's fast, free, and repeatable
# (CI-safe). The lifecycle it exercises is identical to what a spawned LLM agent uses.
#
#   dispatch N tasks -> worker-A claims one then DIES -> reaper requeues the orphan
#   -> worker-B/C drain the queue incl. the requeued task -> assert all completed.
set -uo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COLONY="$ROOT_DIR/colony.py"; REAPER="$ROOT_DIR/reaper/reaper.py"
N="${1:-4}"

echo "== dispatch $N tasks =="
OUT=$(python3 "$COLONY" dispatch --job demo --demo "$N")
WS=$(echo "$OUT" | python3 -c "import sys,json;print(json.load(sys.stdin)['workspace'])")
echo "workspace=$WS"

echo "== worker-A claims one task then DIES =="
python3 "$COLONY" work-sim --workspace "$WS" --worker worker-A --die-after-claim 1 --work-seconds 30 || true

echo "== short-lease reaper daemon (LEASE_TTL=5s, sweep 3s) — the SAME reaper.py wired as the cron =="
COLONY_LEASE_TTL_SEC=5 python3 "$REAPER" --daemon --interval 3 >/tmp/colony-demo-reaper.log 2>&1 &
REAPER_PID=$!
trap 'kill $REAPER_PID 2>/dev/null' EXIT

echo "== worker-B and worker-C drain the queue (incl. the requeued orphan) =="
python3 "$COLONY" work-sim --workspace "$WS" --worker worker-B --work-seconds 2 --max-idle 6 &
python3 "$COLONY" work-sim --workspace "$WS" --worker worker-C --work-seconds 2 --max-idle 6 &
wait %2 %3 2>/dev/null

echo "== settle + final status =="
sleep 3
ST=$(python3 "$COLONY" status --workspace "$WS")
echo "status=$ST"
echo "--- reaper log ---"; grep -E 'requeued|FAILED' /tmp/colony-demo-reaper.log || echo "(reaper requeued nothing — orphan may have already drained)"

python3 - "$ST" "$N" <<'PY'
import sys, json
st = json.loads(sys.argv[1]); n = int(sys.argv[2])
done = st.get("completed", 0)
print(f"\n{'✅ PASS' if done == n else '❌ FAIL'}: {done}/{n} completed, 0 lost"
      if done == n else f"\n❌ FAIL: {done}/{n} completed (st={st})")
sys.exit(0 if done == n else 1)
PY
