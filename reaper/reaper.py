#!/usr/bin/env python3
"""
Colony reaper — the durability core, run as an OpenClaw cron (or standalone daemon).

Scans colony workspaces for `ongoing` tasks whose lease has gone stale (worker presumed
dead) and requeues them (`ongoing -> notstarted`) so another worker re-claims them.
A per-task attempts counter (persisted locally) caps retries: after MAX_ATTEMPTS a task
is marked `failed` instead of requeued, so one poison task can't burn the pool forever.

Deterministic REST client (no LLM). stdlib only.

Config (env vars):
  AGENTRQ_BASE_URL        REST base URL (default: http://localhost:2026/api/v1)
                          Use localhost (not 127.0.0.1) so the session cookie domain matches.
  AGENTRQ_ROOT_TOKEN      root login token (preferred), OR
  AGENTRQ_ROOT_TOKEN_FILE path to a file with the token (default: ~/code/agentrq/agentrq/.root-token.txt)
  COLONY_WS_PREFIX        only touch workspaces whose name starts with this (default: colony-)
  COLONY_LEASE_TTL_SEC    a claimed task older than this (by updatedAt) is "dead" (default: 900)
  COLONY_MAX_ATTEMPTS     requeues before a task is failed instead (default: 3)
  COLONY_STATE_FILE       attempts state (default: ~/.openclaw/state/colony-reaper-attempts.json)

Usage:
  reaper.py --once                 one sweep, then exit (for cron)
  reaper.py --daemon [--interval 30]   loop forever
"""
import argparse, json, os, sys, time, http.cookiejar, urllib.request, urllib.error
from datetime import datetime, timezone

BASE = os.environ.get("AGENTRQ_BASE_URL", "http://localhost:2026/api/v1")
WS_PREFIX = os.environ.get("COLONY_WS_PREFIX", "colony-")
LEASE_TTL = int(os.environ.get("COLONY_LEASE_TTL_SEC", "900"))
MAX_ATTEMPTS = int(os.environ.get("COLONY_MAX_ATTEMPTS", "3"))
STATE_FILE = os.path.expanduser(
    os.environ.get("COLONY_STATE_FILE", "~/.openclaw/state/colony-reaper-attempts.json")
)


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
        sys.exit(f"reaper: no root token (set AGENTRQ_ROOT_TOKEN or AGENTRQ_ROOT_TOKEN_FILE; looked for {path})")


def log(msg):
    print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {msg}", flush=True)


class Client:
    def __init__(self):
        self.cj = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))

    def call(self, method, path, body=None):
        # AgentRQ rate limit: 60 req/IP per 60s; back off on 429.
        for _ in range(10):
            time.sleep(0.35)
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(
                BASE + path, data=data, method=method,
                headers={"Content-Type": "application/json"},
            )
            try:
                with self.op.open(req) as r:
                    t = r.read().decode()
                    return r.status, (json.loads(t) if t.strip() else {})
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(6)
                    continue
                return e.code, e.read().decode()
        return 429, {"error": "rate-limited after retries"}

    def login(self, token):
        st, _ = self.call("POST", "/auth/root/login", {"rootToken": token})
        if st != 200:
            sys.exit(f"reaper: root login failed ({st})")

    def workspaces(self):
        st, r = self.call("GET", "/workspaces")
        if st >= 300:
            sys.exit(f"reaper: list workspaces failed ({st}): {r}")
        return (r.get("workspaces", r) if isinstance(r, dict) else r) or []

    def tasks(self, wsid):
        st, r = self.call("GET", f"/workspaces/{wsid}/tasks")
        if st >= 300:
            log(f"warn: list tasks failed for {wsid} ({st})")
            return []
        return (r.get("tasks", r) if isinstance(r, dict) else r) or []

    def set_status(self, wsid, tid, value):
        st, r = self.call("PATCH", f"/workspaces/{wsid}/tasks/{tid}/status",
                          {"status": {"value": value}})
        return st < 300


def parse_ts(s):
    # Go emits variable-precision fractional seconds; normalize to 6 digits for fromisoformat.
    import re
    s = s.replace("Z", "+00:00")
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$", s)
    if not m:
        return datetime.now(timezone.utc)
    date, frac, tz = m.group(1), (m.group(2) or "0"), m.group(3)
    return datetime.fromisoformat(f"{date}.{(frac + '000000')[:6]}{tz}")


def load_state():
    try:
        return json.load(open(STATE_FILE))
    except (OSError, ValueError):
        return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    json.dump(state, open(tmp, "w"))
    os.replace(tmp, STATE_FILE)


def sweep(cli, state):
    now = datetime.now(timezone.utc)
    requeued, failed, seen = 0, 0, set()
    for ws in cli.workspaces():
        if not str(ws.get("name", "")).startswith(WS_PREFIX):
            continue
        wsid = ws["id"]
        for t in cli.tasks(wsid):
            if t.get("status") != "ongoing":
                continue
            age = (now - parse_ts(t["updatedAt"])).total_seconds()
            if age <= LEASE_TTL:
                continue
            tid = t["id"]
            seen.add(tid)
            attempts = state.get(tid, 0) + 1
            state[tid] = attempts
            if attempts > MAX_ATTEMPTS:
                if cli.set_status(wsid, tid, "failed"):
                    failed += 1
                    log(f"FAILED (poison) ws={ws['name']} task={t.get('title', tid)} "
                        f"attempts={attempts} age={age:.0f}s")
            else:
                if cli.set_status(wsid, tid, "notstarted"):
                    requeued += 1
                    log(f"requeued ws={ws['name']} task={t.get('title', tid)} "
                        f"attempt={attempts}/{MAX_ATTEMPTS} age={age:.0f}s")
    # forget tasks no longer stale/ongoing so counters don't grow unbounded
    for tid in [k for k in state if k not in seen]:
        # keep counters only while a task is actively being reaped this sweep
        del state[tid]
    save_state(state)
    return requeued, failed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="one sweep then exit (cron mode)")
    ap.add_argument("--daemon", action="store_true", help="loop forever")
    ap.add_argument("--interval", type=int, default=30, help="daemon sweep interval seconds")
    args = ap.parse_args()
    if not (args.once or args.daemon):
        args.once = True

    token = root_token()
    cli = Client()
    cli.login(token)

    def one():
        state = load_state()
        rq, fl = sweep(cli, state)
        if rq or fl:
            log(f"sweep: requeued={rq} failed={fl}")
        return rq, fl

    if args.daemon:
        log(f"daemon start: prefix={WS_PREFIX!r} lease_ttl={LEASE_TTL}s "
            f"max_attempts={MAX_ATTEMPTS} interval={args.interval}s")
        while True:
            try:
                one()
            except Exception as e:  # never let the reaper die on a transient error
                log(f"error: {e}")
            time.sleep(args.interval)
    else:
        one()


if __name__ == "__main__":
    main()
