#!/usr/bin/env bash
# Integration tests: build the images, start the bridge-network test stack,
# run the pytest integration suite from the host, and always tear down.
#
#   scripts/itest.sh [extra pytest args]
#
# Env:
#   VRIO_EXTRA_CA     CA bundle passed to the image builds as BuildKit secret
#                     "extra_ca" (for a TLS-intercepting proxy). Optional.
#   VRIO_HOST         adapter address (default 172.30.250.10)
#   VRIO_MODBUS_PORT  Modbus TCP port (default 502)
#   VRIO_PANEL_URL    panel base URL (default http://172.30.250.10:8080)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="$ROOT/tests/integration/docker-compose.test.yml"
export VRIO_HOST="${VRIO_HOST:-172.30.250.10}"
export VRIO_MODBUS_PORT="${VRIO_MODBUS_PORT:-502}"
export VRIO_PANEL_URL="${VRIO_PANEL_URL:-http://${VRIO_HOST}:8080}"
export VRIO_COMPOSE_FILE="$COMPOSE_FILE"
export DOCKER_BUILDKIT=1

compose() { docker compose -f "$COMPOSE_FILE" "$@"; }

cleanup() {
  local rc=$?
  if [ "$rc" -ne 0 ]; then
    compose logs --no-color --tail 200 || true
  fi
  compose down -v --remove-orphans || true
  exit "$rc"
}
trap cleanup EXIT

if [ ! -f "$ROOT/adapter/third_party/OpENer/CMakeLists.txt" ] \
   && [ ! -d "$ROOT/adapter/third_party/OpENer/source" ]; then
  git -C "$ROOT" submodule update --init
fi

secret=()
if [ -n "${VRIO_EXTRA_CA:-}" ]; then
  secret=(--secret "id=extra_ca,src=$VRIO_EXTRA_CA")
fi
docker build "${secret[@]}" -f "$ROOT/adapter/Dockerfile" -t vrio-adapter:latest "$ROOT"
docker build "${secret[@]}" -f "$ROOT/service/Dockerfile" -t vrio-service:latest "$ROOT"

compose down -v --remove-orphans >/dev/null 2>&1 || true
compose up -d --no-build

wait_ready() {
  python3 - "$VRIO_HOST" "$VRIO_PANEL_URL" <<'EOF'
import json, socket, sys, time, urllib.request
host, panel = sys.argv[1], sys.argv[2]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
deadline = time.monotonic() + 60
last = None
while time.monotonic() < deadline:
    try:
        socket.create_connection((host, 44818), timeout=1).close()
        with opener.open(panel + "/api/state", timeout=1) as r:
            st = json.load(r)["status"]
        if st.get("adapter_alive"):
            sys.exit(0)
        last = f"adapter_alive={st.get('adapter_alive')}"
    except Exception as e:  # not up yet
        last = repr(e)
    time.sleep(0.5)
sys.exit(f"stack not ready after 60s: {last}")
EOF
}
wait_ready

cd "$ROOT"
python3 -m pytest tests/integration -m integration -v "$@"
