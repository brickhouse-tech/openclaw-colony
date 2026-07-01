#!/usr/bin/env python3
"""
Durable-colony MVP smoke test (durable task queue x stateless agent workers).

Proves the core durability claim: when a worker dies mid-task, the task is NOT lost.
A reaper detects the stale `ongoing` lease and requeues it; another worker re-claims
and completes it. End state: every task `completed`, 0 lost.

Deterministic: drives a real REST task lifecycle (no flaky LLM agents — the same API
is what an agent speaks over MCP in production). stdlib only.

Config (env vars):
  AGENTRQ_BASE_URL        REST base URL   (default: http://localhost:2026/api/v1)
                          Use localhost (not 127.0.0.1) so the session cookie domain matches.
  AGENTRQ_ROOT_TOKEN      root login token (preferred), OR
  AGENTRQ_ROOT_TOKEN_FILE path to a file containing the root token (default: ./.root-token.txt)
"""
import json, os, re, sys, time, http.cookiejar, urllib.request, urllib.error
from datetime import datetime, timezone

BASE = os.environ.get("AGENTRQ_BASE_URL", "http://localhost:2026/api/v1")


def _root_token():
    tok = os.environ.get("AGENTRQ_ROOT_TOKEN")
    if tok:
        return tok.strip()
    path = os.path.expanduser(os.environ.get("AGENTRQ_ROOT_TOKEN_FILE", ".root-token.txt"))
    try:
        return open(path).read().strip()
    except OSError:
        sys.exit(
            "No root token. Set AGENTRQ_ROOT_TOKEN, or AGENTRQ_ROOT_TOKEN_FILE to a file "
            f"containing it (looked for {path})."
        )


ROOT = _root_token()
LEASE_TTL = 4  # seconds; a worker is "dead" if its ongoing task hasn't been touched in this long

cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

def call(method, path, body=None):
    # rate limiter: 60 req/IP per 60s window -> throttle + back off on 429
    for _ in range(12):
        time.sleep(0.4)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with op.open(req) as r:
                t = r.read().decode()
                return r.status, (json.loads(t) if t.strip() else {})
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(6)        # wait for the window to roll
                continue
            return e.code, e.read().decode()
    return 429, {"error": "rate-limited after retries"}

def parse_ts(s):
    # Go emits variable-precision fractional seconds; py3.9 fromisoformat wants exactly 6
    s = s.replace("Z", "+00:00")
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$", s)
    date, frac, tz = m.group(1), (m.group(2) or "0"), m.group(3)
    return datetime.fromisoformat(f"{date}.{(frac + '000000')[:6]}{tz}")

def log(msg): print(msg, flush=True)

# --- setup -------------------------------------------------------------------
st, _ = call("POST", "/auth/root/login", {"rootToken": ROOT})
assert st == 200, f"login failed: {st}"
wsname = f"colony-smoke-{int(time.time())}"  # unique per run (name collisions error)
st, ws = call("POST", "/workspaces", {"workspace": {"name": wsname,
              "mission": "durable-colony MVP"}})
assert isinstance(ws, dict), f"workspace create failed [{st}]: {ws}"
wsid = (ws.get("workspace") or ws).get("id")
assert wsid, f"workspace create failed: {ws}"
log(f"workspace {wsname} = {wsid}")

def seed(title):
    st, t = call("POST", f"/workspaces/{wsid}/tasks", {"task": {
        "title": title, "createdBy": "root", "body": "unit of work",
        "status": "notstarted", "assignee": "worker"}})
    assert st < 300, f"seed failed {st}: {t}"
    return (t.get("task") or t)["id"]

def tasks():
    st, r = call("GET", f"/workspaces/{wsid}/tasks")
    return r.get("tasks", r) if isinstance(r, dict) else r

def by_id():
    return {t["id"]: t for t in tasks()}

def set_status(tid, s):
    st, r = call("PATCH", f"/workspaces/{wsid}/tasks/{tid}/status", {"status": {"value": s}})
    assert st < 300, f"set_status({s}) failed [{st}]: {r}"
    return True

def reaper(lease_ttl):
    """Requeue ongoing tasks whose lease is stale (worker presumed dead)."""
    now = datetime.now(timezone.utc)
    requeued = []
    for t in tasks():
        if t.get("status") == "ongoing":
            age = (now - parse_ts(t["updatedAt"])).total_seconds()
            if age > lease_ttl:
                set_status(t["id"], "notstarted")
                requeued.append((t["title"], round(age, 1)))
    return requeued

# --- scenario ----------------------------------------------------------------
ids = [seed(f"task-{i+1}") for i in range(5)]
log(f"seeded {len(ids)} tasks (all notstarted)")

# worker A completes task-1 cleanly
set_status(ids[0], "ongoing"); set_status(ids[0], "completed")
log("worker-A: claimed + completed task-1")

# worker A claims task-2, then DIES mid-task (never completes -> orphaned 'ongoing')
set_status(ids[1], "ongoing")
log("worker-A: claimed task-2 (ongoing) ... *** worker dies, leaves it orphaned ***")

# let the lease go stale
time.sleep(LEASE_TTL + 2)

# reaper runs (in prod: a cron every ~30s)
requeued = reaper(LEASE_TTL)
log(f"reaper: requeued stale ongoing tasks -> {requeued}")

# worker B re-claims the requeued orphan and finishes it
orphan = ids[1]
assert by_id()[orphan]["status"] == "notstarted", "orphan was NOT requeued!"
set_status(orphan, "ongoing"); set_status(orphan, "completed")
log("worker-B: re-claimed task-2 and completed it")

# remaining workers finish the rest
for tid in ids[2:]:
    set_status(tid, "ongoing"); set_status(tid, "completed")
log("workers: completed task-3,4,5")

# --- assert 0-loss -----------------------------------------------------------
final = by_id()
done = [t for t in final.values() if t["status"] == "completed"]
log("\n--- RESULT ---")
for t in final.values():
    log(f"  {t['title']:8} -> {t['status']}")
ok = len(done) == len(ids)
log(f"\n{'PASS' if ok else 'FAIL'}: {len(done)}/{len(ids)} completed, 0 lost"
    if ok else f"\nFAIL: only {len(done)}/{len(ids)} completed")
sys.exit(0 if ok else 1)
