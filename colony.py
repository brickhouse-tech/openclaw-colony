#!/usr/bin/env python3
"""
colony.py — dispatcher + worker CLI for the durable agent colony.

The durable task queue (AgentRQ) is the source of truth; workers are stateless pullers.
This CLI owns the *lifecycle* (claim/heartbeat/complete/fail) as deterministic REST calls,
so a worker never has to "remember" to update state — if it dies mid-task, the task stays
`ongoing` and the reaper (reaper/reaper.py) requeues it. The actual *work* is done by
whatever calls `claim` then `complete` — a shell loop (work-sim) or a spawned LLM agent.

Subcommands:
  dispatch  --job NAME [--demo N | --tasks-file F]   create colony-<job>-<ts> + seed tasks
  claim     --workspace W --worker NAME              claim next task -> prints task JSON (exit 3 = none)
  heartbeat --workspace W --task T                   bump the lease (call periodically for long work)
  complete  --workspace W --task T                   mark completed
  fail      --workspace W --task T                   mark failed
  status    --workspace W                            print status counts (exit 0)
  work-sim  --workspace W --worker NAME [...]        deterministic worker loop (for tests/demos)

Config (env): AGENTRQ_BASE_URL, AGENTRQ_ROOT_TOKEN / AGENTRQ_ROOT_TOKEN_FILE,
              COLONY_WS_PREFIX (default colony-). stdlib only.
"""
import argparse, json, os, re, sys, time, http.cookiejar, urllib.request, urllib.error
from datetime import datetime, timezone

BASE = os.environ.get("AGENTRQ_BASE_URL", "http://localhost:2026/api/v1")
WS_PREFIX = os.environ.get("COLONY_WS_PREFIX", "colony-")


def root_token():
    tok = os.environ.get("AGENTRQ_ROOT_TOKEN")
    if tok:
        return tok.strip()
    path = os.path.expanduser(
        os.environ.get("AGENTRQ_ROOT_TOKEN_FILE", "~/code/agentrq/agentrq/.root-token.txt")
    )
    try:
        return open(path).read().strip()
    except OSError:
        sys.exit(f"colony: no root token (set AGENTRQ_ROOT_TOKEN or AGENTRQ_ROOT_TOKEN_FILE; looked for {path})")


def log(msg):
    print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {msg}", file=sys.stderr, flush=True)


class Client:
    def __init__(self):
        self.cj = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))
        st, _ = self._call("POST", "/auth/root/login", {"rootToken": root_token()})
        if st != 200:
            sys.exit(f"colony: root login failed ({st})")

    def _call(self, method, path, body=None):
        for _ in range(10):
            time.sleep(0.35)  # stay under AgentRQ's 60 req/min limit
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(BASE + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
            try:
                with self.op.open(req) as r:
                    t = r.read().decode()
                    return r.status, (json.loads(t) if t.strip() else {})
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(6)
                    continue
                return e.code, e.read().decode()
        return 429, {"error": "rate-limited"}

    def create_workspace(self, name, mission):
        st, r = self._call("POST", "/workspaces", {"workspace": {"name": name, "mission": mission}})
        if st >= 300:
            sys.exit(f"colony: create workspace failed ({st}): {r}")
        return (r.get("workspace") or r)["id"]

    def create_task(self, wsid, title, body):
        st, r = self._call("POST", f"/workspaces/{wsid}/tasks", {"task": {
            "title": title, "createdBy": "dispatcher", "body": body,
            "status": "notstarted", "assignee": "worker"}})
        if st >= 300:
            sys.exit(f"colony: seed task failed ({st}): {r}")
        return (r.get("task") or r)["id"]

    def tasks(self, wsid):
        st, r = self._call("GET", f"/workspaces/{wsid}/tasks")
        if st >= 300:
            sys.exit(f"colony: list tasks failed ({st}): {r}")
        ts = (r.get("tasks", r) if isinstance(r, dict) else r) or []
        ts.sort(key=lambda t: t.get("createdAt", ""))  # FIFO
        return ts

    def set_status(self, wsid, tid, value):
        st, _ = self._call("PATCH", f"/workspaces/{wsid}/tasks/{tid}/status", {"status": {"value": value}})
        return st < 300


# ---- commands ---------------------------------------------------------------

def cmd_dispatch(cli, a):
    ts = int(time.time())
    name = f"{WS_PREFIX}{a.job}-{ts}"
    wsid = cli.create_workspace(name, a.mission or f"colony job {a.job}")
    if a.tasks_file:
        units = json.load(open(a.tasks_file))
    else:
        units = [{"title": f"task-{i+1}", "body": f"Demo unit {i+1}: reply with a 3-line haiku about "
                  f"{['the ocean','a mountain','the desert','a forest','the city','a river'][i % 6]}."}
                 for i in range(a.demo)]
    ids = [cli.create_task(wsid, u["title"], u.get("body", "")) for u in units]
    log(f"dispatched {len(ids)} tasks to {name} ({wsid})")
    print(json.dumps({"workspace": wsid, "name": name, "task_ids": ids}))


def _next_notstarted(cli, wsid):
    for t in cli.tasks(wsid):
        if t.get("status") == "notstarted":
            return t
    return None


def cmd_claim(cli, a):
    # Optimistic claim: pick next notstarted, re-read to confirm still notstarted, then -> ongoing.
    # No REST CAS exists, so work must be idempotent (double-execution is the documented tradeoff).
    t = _next_notstarted(cli, a.workspace)
    if not t:
        log("claim: queue empty")
        sys.exit(3)
    fresh = {x["id"]: x for x in cli.tasks(a.workspace)}.get(t["id"])
    if not fresh or fresh.get("status") != "notstarted":
        log("claim: lost race, retry")
        sys.exit(3)
    if not cli.set_status(a.workspace, t["id"], "ongoing"):
        sys.exit(3)
    log(f"{a.worker} claimed {t.get('title')} ({t['id']})")
    print(json.dumps({"task_id": t["id"], "title": t.get("title"), "body": t.get("body", "")}))


def cmd_heartbeat(cli, a):
    sys.exit(0 if cli.set_status(a.workspace, a.task, "ongoing") else 1)


def cmd_complete(cli, a):
    sys.exit(0 if cli.set_status(a.workspace, a.task, "completed") else 1)


def cmd_fail(cli, a):
    sys.exit(0 if cli.set_status(a.workspace, a.task, "failed") else 1)


def cmd_status(cli, a):
    counts = {}
    for t in cli.tasks(a.workspace):
        counts[t.get("status")] = counts.get(t.get("status"), 0) + 1
    print(json.dumps(counts))


def cmd_work_sim(cli, a):
    """Deterministic worker: claim -> heartbeat while 'working' -> complete. For tests/demos."""
    claimed = 0
    idle = 0
    while idle < a.max_idle:
        t = _next_notstarted(cli, a.workspace)
        if not t:
            idle += 1
            time.sleep(a.poll)
            continue
        idle = 0
        if not cli.set_status(a.workspace, t["id"], "ongoing"):
            continue
        log(f"{a.worker} claimed {t.get('title')}")
        claimed += 1
        if a.die_after_claim and claimed >= a.die_after_claim:
            log(f"{a.worker} *** DIES holding {t.get('title')} (leaves it ongoing) ***")
            sys.exit(1)
        worked = 0
        while worked < a.work_seconds:
            time.sleep(min(a.heartbeat, a.work_seconds - worked))
            worked += a.heartbeat
            cli.set_status(a.workspace, t["id"], "ongoing")  # heartbeat
        cli.set_status(a.workspace, t["id"], "completed")
        log(f"{a.worker} completed {t.get('title')}")
    log(f"{a.worker} idle, exiting (completed work this run)")


def main():
    p = argparse.ArgumentParser(description="durable agent colony: dispatcher + worker CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("dispatch"); d.add_argument("--job", required=True)
    d.add_argument("--mission", default=""); d.add_argument("--demo", type=int, default=4)
    d.add_argument("--tasks-file")

    for name in ("claim",):
        c = sub.add_parser(name); c.add_argument("--workspace", required=True); c.add_argument("--worker", default="worker")
    for name in ("heartbeat", "complete", "fail"):
        c = sub.add_parser(name); c.add_argument("--workspace", required=True); c.add_argument("--task", required=True)
    s = sub.add_parser("status"); s.add_argument("--workspace", required=True)

    w = sub.add_parser("work-sim"); w.add_argument("--workspace", required=True); w.add_argument("--worker", default="worker")
    w.add_argument("--work-seconds", type=int, default=3); w.add_argument("--heartbeat", type=int, default=3)
    w.add_argument("--poll", type=float, default=1.0); w.add_argument("--max-idle", type=int, default=3)
    w.add_argument("--die-after-claim", type=int, default=0)

    a = p.parse_args()
    cli = Client()
    {"dispatch": cmd_dispatch, "claim": cmd_claim, "heartbeat": cmd_heartbeat,
     "complete": cmd_complete, "fail": cmd_fail, "status": cmd_status,
     "work-sim": cmd_work_sim}[a.cmd](cli, a)


if __name__ == "__main__":
    main()
