#!/usr/bin/env bash
# Browser smoke test: starts the server on a throwaway folder and drives the UI in Chromium.
# Needs Playwright with a Chromium build, which are not project dependencies:
#   mkdir pw && cd pw && npm init -y && npm i playwright && npx playwright install chromium
#   PLAYWRIGHT_FROM=/path/to/pw/ ./scripts/e2e.sh
set -euo pipefail
cd "$(dirname "$0")/.."
port="${E2E_PORT:-8792}"
work="$(mktemp -d)"
PYTHONPATH=tests uv run python -c \
  "from test_sim_setup_run import map_png; open('$work/map.png', 'wb').write(map_png(80, 56))"
uv run python -m mapsimulation.api --root "$work/worlds" --port "$port" >"$work/server.log" 2>&1 &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
for _ in $(seq 1 50); do
  curl -sf "http://127.0.0.1:$port/api/health" >/dev/null && break
  sleep 0.2
done
BASE="http://127.0.0.1:$port" DIR="$work" node tests/e2e/smoke.mjs
echo "screenshots and server log are in $work"
