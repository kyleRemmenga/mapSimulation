#!/usr/bin/env bash
# Stop: if this branch changed source code (src/) but no documentation (README.md, docs/, CLAUDE.md),
# ask once for the docs-updater agent before finishing. A nudge, not a gate: it fires once per stop
# (stop_hook_active), so "nothing user-visible changed" is a fine answer.
input=$(cat)
active=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("stop_hook_active", False))' "$input")
[[ "$active" == "True" ]] && exit 0
cd "$CLAUDE_PROJECT_DIR" || exit 0
base=$(git merge-base HEAD main 2>/dev/null || echo HEAD)
changed=$( { git diff --name-only "$base"; git ls-files --others --exclude-standard; } 2>/dev/null | sort -u)
grep -q '^src/' <<<"$changed" || exit 0                       # no source change: nothing to document
grep -qE '^(README\.md|docs/|CLAUDE\.md)' <<<"$changed" && exit 0  # docs were touched too
cat >&2 <<'MSG'
Source changed on this branch but README.md, docs/STATUS.md and CLAUDE.md did not.
Run the docs-updater agent (Agent tool, subagent_type "docs-updater") to bring them up to date,
then finish. If nothing user-visible or architectural changed (a pure refactor or bug fix),
say so in one line and finish; this reminder will not fire again this turn.
MSG
exit 2
