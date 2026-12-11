#!/usr/bin/env bash
# Start a throwaway AgentRQ container for the e2e tests and print the env to export.
# Usage: eval "$(test/agentrq-up.sh [image] [port])"   Stop: docker rm -f colony-test-agentrq
set -euo pipefail
PINNED="$(awk '/^FROM /{print $2; exit}' "$(dirname "$0")/agentrq.Dockerfile")"
IMAGE="${1:-${AGENTRQ_IMAGE:-$PINNED}}"
PORT="${2:-${AGENTRQ_PORT:-2027}}"
NAME=colony-test-agentrq
BASE="${RUNNER_TEMP:-$HOME/.cache}"; mkdir -p "$BASE"
DIR="$(mktemp -d "$BASE/colony-agentrq.XXXXXX")"
mkdir -p "$DIR/_storage" && chmod 0777 "$DIR/_storage"
openssl rand -hex 24 > "$DIR/root-token.txt"
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" -p "$PORT:$PORT" -v "$DIR/_storage:/_storage" \
  -e PORT="$PORT" -e ENV=development \
  -e AGENTRQ_BASE_URL="http://localhost:$PORT" -e AGENTRQ_DOMAIN=localhost \
  -e AGENTRQ_AUTH_JWT_SECRET="$(openssl rand -hex 32)" \
  -e AGENTRQ_AUTH_WORKSPACE_TOKEN_KEY="$(openssl rand -hex 16)" \
  -e AGENTRQ_AUTH_ROOT_LOGIN_ENABLED=true \
  -e AGENTRQ_AUTH_ROOT_ACCESS_TOKEN="$(cat "$DIR/root-token.txt")" \
  -e AGENTRQ_AUTH_ALLOWED_REDIRECT_DOMAINS=localhost \
  "$IMAGE" >/dev/null
for _ in $(seq 60); do
  code="$(curl -s -o /dev/null -w '%{http_code}' -m 2 "http://127.0.0.1:$PORT/api/v1/workspaces" || true)"
  [ "$code" != "000" ] && break
  sleep 1
done
if [ "${code:-000}" = "000" ]; then docker logs "$NAME" >&2; exit 1; fi
echo "export AGENTRQ_BASE_URL=http://localhost:$PORT/api/v1"
echo "export AGENTRQ_ROOT_TOKEN_FILE=$DIR/root-token.txt"
echo "export COLONY_STATE_FILE=$DIR/reaper-state.json"
