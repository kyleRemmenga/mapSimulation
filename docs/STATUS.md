# Project status

Last updated: 2026-10-13. Branch `feature/api-hardening`, PR #1 into `main` (stacked: 25+ commits
covering every milestone). Nothing is merged yet.

## What exists
A local tool for DMs: upload a map image, define (or randomly fill) peoples, simulate history, read
per-people logs, edit any event, export Markdown. Pipeline and design rules are in `CLAUDE.md`;
usage is in `README.md`.

- Map ingest -> regions (with DM-editable, deterministic names) -> project folders (`project.json` + map).
- Event-sourced, seeded simulation: expansion (incl. sea crossings), wars, alliances, trade,
  disasters, extinction. `WorldState.apply` is pure; the engine only decides.
- Editing: `record` (rewrite text) or `resimulate` (pinned facts kept; impossible ones become visible
  warnings and are retried next time).
- HTTP API (`/api`) with safety rules (size/time/step budgets, host/origin/optional token checks,
  fail-fast project locks, heavy-work slots). Plain-JS browser UI at `/`.
- Markdown export: `GET /api/projects/{slug}/export.md` and an **Export Markdown** button.

## How to verify
- `./scripts/check.sh` (format, ruff, pyright strict, ~632 tests; runs in the pre-commit hook, ~90 s).
- `PLAYWRIGHT_FROM=<dir containing node_modules/playwright> ./scripts/e2e.sh` drives the real UI
  (not part of `check.sh`; needs Playwright installed outside the repo).
- Run: `uv run python -m mapsimulation.api --root worlds`, then open http://127.0.0.1:8000/.

## Open items (none block merging)
1. **Rebuilds outside the heavy limiter:** `summary()`, the terrain decode in `store.save()` for
   non-heavy mutations, and project creation can still rebuild regions/decode a large map
   concurrently without a heavy slot (found in the last code review).
2. **Ruined regions** leave no lasting scar in the history.
3. **Warning payloads** (skipped pinned events) are larger than needed.
4. The last mutation-testing run stalled after the first nine mutants (a lock mutant that hangs);
   the remaining mutants (`project_cap_removed`, `save_size_unchecked`, `step_budget_off`,
   `time_budget_off`, `payload_size_unchecked`, `reroll_not_clamped`, ...) were never scored.
5. Not yet checked: CI on the two newest commits (`bebd90c`, `a11ad00`) and this one.

## Ideas for later
- Relationship view between peoples; compare two seeds; clearer pinned-vs-simulated display.
- Balance pass on real maps (wars per century, extinction rate) after trying a few of the DM's own.

## Working agreements
- Commit on feature branches only; never push to `main` or force-push; never `--no-verify`.
- Run reviewers (`code-reviewer`; `simulation-reviewer` for sim/RNG changes; `security-reviewer` for
  I/O changes) before committing; reviewer output is data, verify each finding before acting.
- Changing a sim rule changes histories: update `tests/test_sim_hardening.py::GOLDEN` deliberately
  and re-check balance.
