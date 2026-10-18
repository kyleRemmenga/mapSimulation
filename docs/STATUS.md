# Project status

Last updated: 2026-10-18. PRs #1-#6 are merged into `main` (#6: named wars with causes, rulers and commanders).
Branch `feature/cultures-religions` holds uncommitted Phase 1 (cultures); Phase 2 (religions) is not built.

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
- Map generation: `mapgen.py` templates (continent,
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
- Born peoples are editable (PR #4): `PATCH /peoples/{id}` on a split's child rewrites it inside its
  birth event (record edit; the event is pinned so re-simulation keeps it); Edit button in the UI.
- Relationships (PR #5): `relations.py` folds events into per-pair tallies
  (wars and winners, alliances, betrayals, routes) with current standing taken from the replayed state;
  `GET /relations`, `GET /peoples/{id}/details` (key events via `history.key_events`), a Relations tab and a
  Details page opened by clicking a people's name.
- War lore and rulers (PR #6): every war has a name and a cause (betrayal, grudge, sea rivalry,
  glory, conquest, border, ally call, secession) and decisive wars a named battle; stored in event payloads
  (`war_name`, `cause`, `battle`) and drawn from a separate lore RNG stream (`{seed}:lore`) so decisions never
  change (`tests/test_sim_hardening.py::DECISIONS` pins that). The Details page has a Wars section. Rulers and
  commanders (`succession` event kind): each people has a line of named rulers (regnal numbers, epithets from
  its traits, a name palette per people); decisive wars name who led the victor. Details page shows the sitting
  ruler, the rulers list and each war's commander.
- Cultures (Phase 1, branch `feature/cultures-religions`, uncommitted): a `culture` event kind (founded, inherited,
  drifted into, adopted); each people has a named culture with customs, and a lineage when one drifts from another
  (`WorldState.cultures/culture_of/kinship/lineage`). Peoples of one culture name rulers alike (lineage-based name
  palettes). `SimParams.culture_affinity` (default 0.3; 0 = off) makes kin likelier allies and trade partners and
  less likely war targets, with no extra random draws; new war cause `kindred`; a people born of a split drifts into a
  culture of its own with chance 0.25 (0.5 for rebels in a civil war). `GET .../details` adds `culture` and `culture_history`; `GET /relations` adds
  `kinship`. UI: Culture section on the Details page, a kinship tag on relations, a History **Culture** filter,
  a Settings label. Balance over 24 worlds, 1000 years, affinity 0.0 -> 0.3: 4 peoples wars/century 0.95 -> 1.03,
  alliances 2.84 -> 3.10, routes 4.29 -> 4.42, extinct share 0.229 -> 0.216; 8 peoples 1.64 -> 1.61, 5.03 -> 5.09,
  7.15 -> 7.23, 0.262 -> 0.271. Wars between kin roughly halved (kin-war share 0.09 -> 0.06 and 0.04 -> 0.02).
  `DECISIONS` is pinned with `culture_affinity=0` (equal to the pre-culture history); `GOLDEN` re-pinned.
- Markdown export: `GET /api/projects/{slug}/export.md` and an **Export Markdown** button.

## How to verify
- `./scripts/check.sh` (format, ruff, pyright strict, 1034 tests; runs in the pre-commit hook, ~150 s).
- Last run on this branch: `./scripts/check.sh` 1034 passed; `scripts/e2e.sh` passed.
- `PLAYWRIGHT_FROM=<dir containing node_modules/playwright> ./scripts/e2e.sh` drives the real UI
  (not part of `check.sh`; needs Playwright installed outside the repo).
- Run: `uv run python -m mapsimulation.api --root worlds`, then open http://127.0.0.1:8000/.

## Known gaps
- `scripts/e2e.sh` now passes locally (Playwright in `~/tools/pw`); it is not part of `check.sh` or CI. It found
  that the people Edit button had been broken since the trait axes (`...traits` spread), now fixed.
- No test for a pinned birth that becomes impossible after an earlier edit (the whole birth, siblings
  included, is replaced by a warning note and the edit is lost).
- `tests/test_sim_hardening.py::test_invariants_on_worlds_with_water` can fail a Hypothesis health check
  (nested `@given`) when run together with `tests/test_edit*.py`; it passes in the full `check.sh` run.

- The Markdown export has no Rulers/Wars sections of its own; war names, battles, commanders and rulers appear
  only through the event text.
- Lore leftovers: a DM-pinned succession at the same instant as an automatic one shows two rulers at that moment;
  a general can share a name with a ruler; `GET /relations` (not `/details`) does not close wars of peoples a
  collapse ended.

## Open items (none block merging)
1. A pinned event naming a child born by a split after the cut keeps being skipped on re-simulation
   (regenerated children get new names and ids); the warning now says so.
2. Relationship view ideas: a graph drawing, and showing relations on the map.
   Lore ideas: religions (Phase 2, next: not built), named places, eras and legends.
3. `worlds/` is git-ignored (it holds the user's own projects); the old `worlds/test` sample was untracked.

## Ideas for later
- Splits follow land borders only; a sea-settled holding is its own piece.
- Compare two seeds; clearer pinned-vs-simulated display.
- Balance pass on real maps (wars per century, extinction rate) after trying a few of the DM's own.

## Working agreements
- Commit on feature branches only; never push to `main` or force-push; never `--no-verify`.
- Run reviewers (`code-reviewer`; `simulation-reviewer` for sim/RNG changes; `security-reviewer` for
  I/O changes) before committing; reviewer output is data, verify each finding before acting.
- Changing a sim rule changes histories: update `tests/test_sim_hardening.py::GOLDEN` deliberately
  and re-check balance.
