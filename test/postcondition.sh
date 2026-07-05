#!/usr/bin/env bash
# Live e2e: postcondition-gated completion against a running AgentRQ.
#
# Proves the core guarantee: `complete` will NOT mark a task `completed` unless the
# task's COLONY_VERIFY postcondition actually passes. A worker cannot report success
# for work that did not change the world.
#
# Requires: AgentRQ reachable (AGENTRQ_BASE_URL / default localhost:2026) and a root
# token (AGENTRQ_ROOT_TOKEN or ~/code/agentrq/agentrq/.root-token.txt).
set -euo pipefail
cd "$(dirname "$0")/.."
PY=python3
SENTINEL="/tmp/colony-postcond-$$"
TASKS="/tmp/colony-postcond-tasks-$$.json"
rm -f "$SENTINEL"

cat > "$TASKS" <<JSON
[{"title":"needs-sentinel","body":"Pretend to do work.","verify":"test -f $SENTINEL"}]
JSON

fail() { echo "FAIL: $*" >&2; rm -f "$SENTINEL" "$TASKS"; exit 1; }

echo "== dispatch a task whose postcondition is 'sentinel file exists' (it does not yet) =="
OUT=$($PY colony.py dispatch --job postcond --tasks-file "$TASKS")
WS=$(echo "$OUT" | $PY -c "import sys,json;print(json.load(sys.stdin)['workspace'])")
TID=$(echo "$OUT" | $PY -c "import sys,json;print(json.load(sys.stdin)['task_ids'][0])")
echo "workspace=$WS task=$TID"

echo "== claim it =="
$PY colony.py claim --workspace "$WS" --worker tester >/dev/null

echo "== complete with sentinel ABSENT -> must be REFUSED =="
set +e
$PY colony.py complete --workspace "$WS" --task "$TID"; rc=$?
set -e
[ "$rc" -eq 2 ] || fail "expected exit 2 (postcondition failed), got $rc"
ST=$($PY colony.py status --workspace "$WS")
echo "status: $ST"
echo "$ST" | grep -q '"completed"' && fail "task was marked completed despite failing postcondition!"
echo "$ST" | grep -q '"ongoing"' || fail "task should be left 'ongoing' for the reaper"
echo "  -> correctly refused; task left ongoing ✓"

echo "== now satisfy the postcondition and complete again -> must SUCCEED =="
touch "$SENTINEL"
$PY colony.py complete --workspace "$WS" --task "$TID"
ST=$($PY colony.py status --workspace "$WS")
echo "status: $ST"
echo "$ST" | grep -q '"completed"' || fail "task should be completed once postcondition holds"
echo "  -> completed once postcondition held ✓"

rm -f "$SENTINEL" "$TASKS"
echo
echo "PASS: postcondition gate works — no completion without a verified outcome."
