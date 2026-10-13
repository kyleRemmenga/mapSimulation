#!/usr/bin/env bash
# Stop: block finishing while format/lint/types/tests fail. Skips if the hook already re-fired once.
input=$(cat)
active=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("stop_hook_active", False))' "$input")
[[ "$active" == "True" ]] && exit 0
cd "$CLAUDE_PROJECT_DIR" || exit 0
# Only gate when Python files have changed.
git status --porcelain | grep -qE '\.py$|pyproject.toml' || exit 0
if ! out=$(./scripts/check.sh 2>&1); then
  echo "scripts/check.sh failed; fix before finishing:" >&2
  echo "$out" | tail -40 >&2
  exit 2
fi
