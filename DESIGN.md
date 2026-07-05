# Level 1 — Durable Sub-Agent Shim (OpenClaw × AgentRQ)

**Date:** 2026-06-30 · **Status:** design · **Goal:** an OpenClaw sub-agent that dies
mid-task leaves a **re-claimable task** instead of vanishing. No OpenClaw core fork changes.

## The problem (observed twice today)
OpenClaw fans out work via `sessions_spawn`. The spawned agent holds its task state
**in-process**. When the gateway cycled, two background agents died and their work was
**lost with no trace** — I had to re-discover and redo it inline. In-process state is the bug.

## The pattern (what AgentRQ gives us)
**The task is the source of truth; the agent is a stateless puller.**
- Work lives as a row in a durable store (AgentRQ's SQLite/Postgres), not in an agent's memory.
- An agent *claims* a task (status → `ongoing`), works, then `completed`/`failed`.
- A dying agent just leaves its task `ongoing` with a stale timestamp. A **reaper** requeues it
  (`ongoing` → `notstarted`), and the next agent re-claims it. **Nothing is lost.**

This is exactly AgentRQ's model — we don't build the queue, dashboard, human-in-loop, or
MCP agent-integration; they exist. We add the *lease + reaper* glue.

## Mapping to AgentRQ primitives (already present)
| need | AgentRQ primitive |
|---|---|
| durable work item | **task** (status enum: `notstarted/ongoing/waiting/blocked/completed/failed/cron`) |
| claim next work | `getTask` (no id → dequeues next `notstarted` for the agent) |
| state transitions | `updateTaskStatus` |
| assignment | `updateTaskAssignee` |
| fan-out / supervise | **CoreMCP** supervisor: `createTask`, `listAllTasks`, `respondToTask`, `updateTaskAssignee` |
| human-in-loop approval | `respondToTask` (allow/deny) + dashboard |
| progress / checkpoint | `reply` (writes to task thread) |
| recurring work | `cron_schedule` on `createTask` |

**Gap:** no native *lease/heartbeat* field. Emulate it: a claimed task is `ongoing`, and the
reaper treats `ongoing` + `updatedAt older than LEASE_TTL` as "agent died" → requeue. Workers
heartbeat by periodically touching the task (`reply` or a no-op `updateTaskStatus(ongoing)`),
which bumps `updatedAt`.

## Components (the shim — a standalone side project, no core fork)
1. **Dispatcher** — instead of `sessions_spawn` per unit, create AgentRQ tasks (CoreMCP
   `createTask`) in a `colony-<job>` workspace. One task = one unit of work + its spec.
2. **Worker pool** — OpenClaw spawns N worker agents (normal `claude` sessions, each with the
   AgentRQ `.mcp.json` from Level 0). Each worker loops:
   `getTask` → `updateTaskStatus(ongoing)` → do work (heartbeating via `reply`) →
   `updateTaskStatus(completed)` (or `failed`/`blocked`). Stateless: any worker, any task.
3. **Reaper** (the durability core) — a tiny daemon/cron: scan `ongoing` tasks; if
   `now - updatedAt > LEASE_TTL`, requeue → `notstarted` (increment an `attempts` counter;
   after `MAX_ATTEMPTS` → `failed` + escalate). This is what survives agent death.
4. **Supervisor** — CoreMCP-connected agent (or human via dashboard) watches `blocked`/`failed`,
   approves sensitive actions (`respondToTask`), and decides retry vs escalate.

## How it hooks OpenClaw — zero core changes
- **Dispatcher + reaper** run as OpenClaw **crons** / a TaskFlow job (or a standalone Go/TS
  service against AgentRQ's REST+MCP API).
- **Workers** are ordinary spawned Claude agents pointed at the workspace via `.mcp.json`
  (Level 0 config, already proven). They gain `getTask`/`updateTaskStatus`/`reply` as MCP tools.
- The shim lives in its own repo (e.g. `brickhouse-tech/openclaw-colony`). `~/code/openclaw`
  stays low-divergence — nothing here touches its source.

## Postcondition-gated completion (turn-completed ≠ work-happened)
The reaper recovers **dead workers**. It does *not* catch a worker that runs to a clean
exit while changing nothing — the "green light welded over a broken sensor" failure, where
a scheduler reports `ok` because the *turn completed*, not because the *work happened*.

The fix: a task may carry a **postcondition** in its body —

```
COLONY_VERIFY: <shell command>
```

`colony.py complete` runs that command and only transitions the task to `completed` if it
exits 0. On failure it leaves the task **`ongoing`**, so the reaper requeues it (bounded by
`attempts`). The check lives in the **task** (source of truth), not the worker, so a buggy
or lying worker cannot skip it. Examples: `test -f <artifact>`, `brew outdated | grep -qx ''`,
`curl -fsS localhost:PORT/health`. Override at the CLI with `--verify CMD`; escape hatch
`--no-verify`. Verified live by `test/postcondition.sh`; pure-function unit tests in
`test/test_verify.py`.

## Failure modes to design for
- **Double-execution** on requeue → make task work **idempotent**, or checkpoint progress in the
  task thread (`reply`) and resume from the last checkpoint. Reaper requeue must be safe to re-run.
- **Poison task** (always crashes the worker) → `attempts` cap → `failed` + supervisor escalation,
  so one bad task can't burn the pool forever.
- **Reaper itself dies** → it's stateless + idempotent; run it on a short OpenClaw cron so a
  missed tick just delays requeue, never loses it. (Watchdog the watchdog lightly.)
- **Lease too short** → a slow-but-alive worker gets its task stolen → duplicate work. Tune
  `LEASE_TTL` > longest expected step; heartbeat at `LEASE_TTL/3`.

## MVP (smallest thing that proves durability)
1. One workspace `colony-smoke`. Dispatcher seeds 5 trivial tasks.
2. 2 worker agents claim + complete them, heartbeating.
3. **Kill a worker mid-task** (simulate the gateway cycle).
4. Reaper (LEASE_TTL=2m, cron every 30s) requeues the orphaned `ongoing` task.
5. The surviving worker re-claims and finishes it. **0 tasks lost** = success.

## Decision: AgentRQ-backed vs TaskFlow-native
- **AgentRQ-backed (this design):** get the durable queue + dashboard + human-in-loop + MCP
  integration for free; you build only lease+reaper. Cost: a dependency on the AgentRQ service.
- **TaskFlow-native:** no extra service, but you reimplement the queue, reaper, dashboard, and
  agent wiring yourself. More code, less visibility.
**Recommendation:** AgentRQ-backed for the eval — it's the whole point of having stood it up, and
the lease+reaper is ~a day of work. If it proves out and you want to drop the dependency later,
the *pattern* ports cleanly to TaskFlow.
