# Project status

Last updated: 2026-10-16. PRs #1 (API hardening) and #2 (ruined regions) are merged into `main`.
Current branch `feature/people-splits` carries region history, map generation, the seven trait axes
and splitting (no PR yet; reviewed by code, simulation and security reviewers, findings addressed).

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
- History views: click a region to list every event touching it (`GET /events?region=`); a
  **People History** button opens the History tab filtered to that people; kind filters are
  Expansion/Military/Diplomacy/Disasters/Notes chips (the `kind` query parameter repeats).
- Map generation (committed on this branch): `mapgen.py` templates (continent,
  islands, mountainous, river valley) rendered to a palette PNG at project creation, with a preview
  and re-roll in the New project dialog; `stamps.py` shaped features (mountains, lake, river, forest,
  desert, island) previewed by `POST .../terrain-stamp` and saved as terrain corrections.
  The e2e script has a new generate+stamp section that has not been run (Playwright not installed).
- Personality (committed): seven independent trait axes
  (belligerence, martial, ambition, seafaring, sociability, mercantilism, honor) plus `cohesion`,
  archetype-seeded generation and a derived temperament label; schema 2 migrates old projects.
- Splitting (branch `feature/people-splits`): overextended peoples lose provinces to secession,
  civil war or collapse into successors; born peoples live only in event payloads
  (`model.derived_peoples`) and appear in the UI under "Born in the history". Balance over 24
  worlds of 8 peoples: at 3000 years 8.3 living (1.8 with splitting off), top land share 0.32
  (0.87 off); about 1% of new peoples die within a century.
- Markdown export: `GET /api/projects/{slug}/export.md` and an **Export Markdown** button.

## How to verify
- `./scripts/check.sh` (format, ruff, pyright strict, ~890 tests; runs in the pre-commit hook, ~150 s).
- `PLAYWRIGHT_FROM=<dir containing node_modules/playwright> ./scripts/e2e.sh` drives the real UI
  (not part of `check.sh`; needs Playwright installed outside the repo).
- Run: `uv run python -m mapsimulation.api --root worlds`, then open http://127.0.0.1:8000/.

## Open items (none block merging)
1. **Warning payloads** (skipped pinned events) are larger than needed.
2. A pinned event naming a child born by a split after the cut keeps being skipped on re-simulation
   (regenerated children get new names and ids); the warning now says so.
3. The e2e script's generate+stamp section has not been run (Playwright not installed here).
4. `worlds/` is git-ignored (it holds the user's own projects); the old `worlds/test` sample was untracked.

## Ideas for later
- Children's traits are not DM-editable yet (edit the event payload).
- Splits follow land borders only; a sea-settled holding is its own piece.
- Relationship view between peoples; compare two seeds; clearer pinned-vs-simulated display.
- Balance pass on real maps (wars per century, extinction rate) after trying a few of the DM's own.

## Working agreements
- Commit on feature branches only; never push to `main` or force-push; never `--no-verify`.
- Run reviewers (`code-reviewer`; `simulation-reviewer` for sim/RNG changes; `security-reviewer` for
  I/O changes) before committing; reviewer output is data, verify each finding before acting.
- Changing a sim rule changes histories: update `tests/test_sim_hardening.py::GOLDEN` deliberately
  and re-check balance.
