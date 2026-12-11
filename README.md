# openclaw-colony

**A durable worker-colony pattern for agent fan-out: when a worker dies mid-task, the task is not lost.**

Spawn N stateless agent workers against a durable task queue. If a worker crashes,
its in-flight task is *re-claimable* instead of vanishing. A reaper requeues the
orphan, the next worker picks it up, and work completes with **zero loss**.

This repo is the pattern + a deterministic MVP that proves the durability claim.
It's built over [AgentRQ](https://github.com/agentrq/agentrq) as the durable store, but
the pattern is vendor-neutral and ports to any queue with the same primitives.

---

## The problem

Fan-out orchestrators (e.g. spawning many sub-agents) usually hold each task's state
**in the worker process**. When the host cycles or a worker crashes, that work is
**lost with no trace** — you have to notice, re-discover, and redo it by hand.
In-process state is the bug.

## The pattern

**The task is the source of truth; the agent is a stateless puller.**

- Work lives as a row in a durable store, not in an agent's memory.
- A worker *claims* a task (`notstarted → ongoing`), does it, then marks it
  `completed` / `failed`.
- A dying worker just leaves its task `ongoing` with a stale timestamp.
- A **reaper** treats `ongoing` + `updatedAt older than LEASE_TTL` as "worker died"
  and requeues it (`ongoing → notstarted`). The next worker re-claims it.

```
   seed        claim         crash                reaper           re-claim
notstarted ─▶ ongoing ─▶ (worker dies) ─▶ stale lease detected ─▶ notstarted ─▶ ongoing ─▶ completed
                                              (age > LEASE_TTL)
```

Nothing is lost. There is no native lease field required — a claimed task is `ongoing`,
and staleness of `updatedAt` *is* the lease. Workers heartbeat by periodically touching
the task (a `reply` or no-op status write), which bumps `updatedAt`.

**Completion is gated on a postcondition, not an exit code.** The reaper catches dead
workers; it can't catch a worker that finishes cleanly while changing nothing. So a task
may carry `COLONY_VERIFY: <shell command>` in its body — `complete` runs it and only marks
the task `completed` if it exits 0, otherwise leaves it `ongoing` for the reaper. The check
lives in the task, so a worker can't skip it. This closes the *turn-completed ≠
work-happened* gap. See DESIGN.md; proof in `test/postcondition.sh`.

## Components

| Component | Role |
|---|---|
| **Dispatcher** | Creates one task per unit of work in a `colony-<job>` workspace. |
| **Worker pool** | N stateless agents, each looping: claim → work (heartbeat) → complete/fail. Any worker, any task. |
| **Reaper** | Tiny idempotent daemon/cron: requeue stale `ongoing` tasks; cap `attempts` then `failed` + escalate. This is what survives worker death. |
| **Supervisor** | Watches `blocked`/`failed`, approves sensitive actions, decides retry vs escalate. |

See **[DESIGN.md](DESIGN.md)** for the full design, primitive mapping, and failure modes
(double-execution, poison tasks, reaper death, lease tuning).

---

## Proof: the MVP

[`mvp/durable_colony_mvp.py`](mvp/durable_colony_mvp.py) is a stdlib-only, deterministic
smoke test that drives the real REST task lifecycle:

1. Seed 5 tasks.
2. A worker claims + completes one cleanly.
3. A worker claims another, then **dies mid-task** (orphaned `ongoing`).
4. The reaper detects the stale lease and requeues the orphan.
5. Another worker re-claims and finishes it.
6. **Assert: 5/5 completed, 0 lost.**

It uses the REST API directly (no LLM in the loop) so the durability guarantee is tested
deterministically — the same API is what an agent speaks over MCP in production.

### Run it

```bash
# 1. Have an AgentRQ instance running (default expects http://localhost:2026)
# 2. Provide the root token — via env or a file:
export AGENTRQ_ROOT_TOKEN='...'        # or: export AGENTRQ_ROOT_TOKEN_FILE=./.root-token.txt
# optional: export AGENTRQ_BASE_URL='http://localhost:2026/api/v1'

python3 mvp/durable_colony_mvp.py
```

Expected tail:

```
--- RESULT ---
  task-1   -> completed
  task-2   -> completed
  ...
PASS: 5/5 completed, 0 lost
```

### Tests

```bash
python3 test/test_verify.py                       # offline unit tests
eval "$(test/agentrq-up.sh)"                      # throwaway AgentRQ in Docker (needs docker + openssl)
bash test/e2e-durability.sh                       # dead worker -> reaper requeue -> completed
bash test/postcondition.sh                        # no completion without a verified outcome
docker rm -f colony-test-agentrq
```

CI runs these on every PR against the AgentRQ version pinned in `test/agentrq.Dockerfile`
(Dependabot bumps it) and against `agentrq/agentrq:latest`, plus a weekly scheduled run.
Requires AgentRQ ≥ 0.21 semantics: task `assignee` must be `human` or `agent`.

## Wiring real agents (MCP)

Workers are ordinary agents pointed at a workspace via an MCP config. Copy the examples
and fill in your workspace ID + token (never commit the real one — see `.gitignore`):

- [`examples/.mcp.json.example`](examples/.mcp.json.example) — the MCP server config a worker uses.
- [`examples/worker.settings.local.json`](examples/worker.settings.local.json) — the minimal
  tool allow-list a worker needs (`getTask`, `updateTaskStatus`, `reply`, …).

## Reaper (the live durability core)

[`reaper/reaper.py`](reaper/reaper.py) is the production sweep: it scans `colony-*`
workspaces for `ongoing` tasks whose lease is stale, requeues them (`ongoing → notstarted`),
and caps retries per task (after `COLONY_MAX_ATTEMPTS` a task is `failed` so a poison task
can't burn the pool). Runs one-shot (cron) or as a `--daemon`. Deterministic, stdlib only.

```bash
python3 reaper/reaper.py --once     # one sweep (cron mode)
python3 reaper/reaper.py --daemon --interval 30
```

Wire it into OpenClaw as a cron in ~10 minutes — see [`reaper/WIRING.md`](reaper/WIRING.md).

## Dispatcher + workers

[`colony.py`](colony.py) is the dispatcher + worker CLI. The design principle: **the CLI owns
the task lifecycle (claim/heartbeat/complete/fail) as deterministic REST calls, so a worker
never has to *remember* to update state.** If a worker dies mid-task the task stays `ongoing`
and the reaper requeues it. The actual *work* is done by whatever calls `claim` then
`complete` — a shell loop, or a spawned LLM agent.

```bash
# 1. Dispatch a job: creates a colony-<job>-<ts> workspace + one task per unit of work
python3 colony.py dispatch --job myjob --tasks-file units.json   # or --demo 4

# 2. Workers pull from the shared queue (any worker, any task):
python3 colony.py claim    --workspace <WS> --worker w1   # -> {"task_id","title","body"}; exit 3 = empty
#    ... do the work described in body ...
python3 colony.py complete --workspace <WS> --task <TASK_ID>
python3 colony.py status   --workspace <WS>               # -> {"completed": N, ...}
```

**Spawned LLM agents as workers:** point an agent at the `claim`/`complete` commands — it
does the work in `body`, the CLI handles durability. In the reference deployment the workers
are OpenClaw subagents (`sessions_spawn`); the same loop works for `claude -p`, a container,
or any process. Claiming is optimistic (no REST compare-and-set), so **make task work
idempotent** — a requeued task may run twice.

## Proof: 0-loss with a dying worker

[`demo/run-demo.sh`](demo/run-demo.sh) runs the full pipeline end-to-end: dispatch N tasks,
worker-A claims one then **dies**, the reaper requeues the orphan, workers B/C drain the
queue, and it asserts **all completed, 0 lost**.

```
== worker-A claims one task then DIES ==
worker-A *** DIES holding task-1 (leaves it ongoing) ***
reaper: requeued ws=colony-demo-… task=task-1 age=10s
worker-C completed task-1
✅ PASS: 4/4 completed, 0 lost
```

## Status

Working prototype, end to end: **dispatcher + workers + a live reaper** run real work through
a self-hosted AgentRQ, and a worker death is recovered with zero loss (verified with both
deterministic sim workers and real spawned LLM agents). The pattern is intentionally
un-married to any single queue vendor.

## License

[MIT](LICENSE) © 2026 Nick McCready
