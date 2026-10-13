#!/usr/bin/env bash
# PostToolUse(Edit|Write): auto-format and auto-fix the edited Python file; surface remaining lint errors.
f=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("tool_input",{}).get("file_path",""))')
[[ "$f" == *.py ]] || exit 0
cd "$CLAUDE_PROJECT_DIR" || exit 0
uv run --quiet ruff format "$f" >/dev/null 2>&1
if ! out=$(uv run --quiet ruff check --fix "$f" 2>&1); then
  echo "$out" >&2
  exit 2
fi
