# Wiring the reaper into OpenClaw

The reaper is the one piece that must run continuously for the durability guarantee to
be *active* (not just provable). It's wired as an OpenClaw **cron** that execs the
deterministic sweep script — no OpenClaw core changes, no root.

## How it's wired (reference deployment)

- **Job:** `Colony Reaper`, an OpenClaw **command** cron. It runs the script directly on the
  Gateway host, with no model turn and no token cost.
- **Schedule:** every 10 minutes (`3,13,23,33,43,53 * * * *`, `America/New_York`).
- **Output:** silent on a clean sweep; prints one line per `requeued` / `FAILED` task.

```bash
openclaw cron add --name "Colony Reaper" \
  --cron "3,13,23,33,43,53 * * * *" --tz America/New_York \
  --command-argv '["bash","/path/to/openclaw-colony/reaper/run-reaper.sh"]'
```

Check it with `openclaw cron show <id>`: `status: ok` with no output means nothing was stale.

Detection latency = cron interval + `COLONY_LEASE_TTL_SEC`. With the defaults (10 min
cron, 900 s lease) a dead worker's task is requeued within ~25 min worst case. Tighten
both under heavier load.

## Alternative: standalone daemon

For sub-minute detection, run the daemon instead and let a slower cron watchdog restart
it if it dies:

```bash
nohup python3 reaper/reaper.py --daemon --interval 30 >> ~/.openclaw/logs/colony-reaper.log 2>&1 &
```

## Tunables (env)

| var | default | meaning |
|---|---|---|
| `COLONY_WS_PREFIX` | `colony-` | only touch workspaces with this name prefix |
| `COLONY_LEASE_TTL_SEC` | `900` | `ongoing` older than this (by `updatedAt`) = dead worker |
| `COLONY_MAX_ATTEMPTS` | `3` | requeues before a task is `failed` (poison-task cap) |
| `AGENTRQ_ROOT_TOKEN` / `_FILE` | file default | auth |
| `AGENTRQ_BASE_URL` | `http://localhost:2026/api/v1` | AgentRQ REST base |

## Not yet wired (next pieces)

The reaper makes recovery *active*. Fan-out is still in-process until these land:

- **Dispatcher** — turn an OpenClaw fan-out job into `colony-<job>` tasks.
- **Worker loop** — spawned agents that `getTask` → work (heartbeat) → complete/fail.

See [`../DESIGN.md`](../DESIGN.md).
