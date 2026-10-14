#!/usr/bin/env bash
# Single source of truth for "is the project healthy": used by hooks, CI, and agents.
set -euo pipefail
cd "$(dirname "$0")/.."
uv run ruff format --check .
uv run ruff check .
uv run pyright
uv run pytest -q
