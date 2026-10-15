# mapSimulation

Python 3.12 map simulation. Managed with `uv`.

## Commands
- `./scripts/check.sh` — format check, lint, pyright (strict), pytest + coverage. **Must pass before finishing any task.** CI runs the same script.
- `uv run pytest tests/path::test_name` — single test
- `uv run ruff format . && uv run ruff check --fix .` — format / autofix
- `uv add <pkg>` / `uv add --dev <pkg>` — dependencies (never edit the lockfile by hand)

## Layout
- `src/mapsimulation/` — library code; `tests/` covers it (`tests/sim_helpers.py` has shared builders).
- Pipeline: `mapgrid` (image -> terrain) -> `regions` (land -> regions + adjacency) -> `model`/`project`/`storage` (peoples, events, config, on-disk folders) -> `sim/` (history engine) -> `history` (per-people logs).

## Simulation design (read before touching `sim/`)
- **Event-sourced.** `sim/state.py:WorldState` is the pure fold of `apply(event)` over the event list; `apply` uses no randomness. Every event carries all it needs (see the table in that module). The engine (`sim/engine.py`) only *decides*, builds an `Event`, and applies it through the same reducer, so live state always equals `replay(events)`. Never mutate state outside `apply`.
- **Derived data is never stored**: terrain, regions, per-people logs and world state are recomputed from map + config + events.
- New event kinds need: a reducer handler in `state.py`, ownership changes via `_assign`/`_release` (they commit population growth first), tests in `tests/test_sim_state.py`, and an entry in the engine if the sim should generate them.
- Tunable numbers live in `SimParams` (per-project, user-facing) or named constants at the top of `engine.py`. Changing a rule or constant changes histories: `tests/test_sim_hardening.py::GOLDEN` pins a reference run's digest; update it deliberately after inspecting the new history, and re-run the balance check (wars per century, extinction rate) since `SimParams` defaults are calibrated.
- **Peoples' traits** (`model.TRAIT_FIELDS`): seven independent 0..1 axes, each decision driven by one axis so traits can never cancel out (`ambition` covers expansion and decision tempo, `honor` covers betrayal and allies answering calls): `belligerence` (starts wars), `martial` (wins them), `ambition` (land expansion and decision pace), `seafaring` (sea settlement), `sociability` (alliances), `mercantilism` (trade routes), `honor` (betrayal; allies answering calls). Don't make one axis feed two decisions or two axes feed one. Generated peoples are rolled from archetypes (`traits.py`: coherent combinations plus jitter) and `traits.temperament()` names the nearest archetype for display (derived, never stored). `engine.py` scales (`_WAR_SCALE`, `_BETRAYAL_SCALE`) keep a middling people near the old three-trait behaviour; schema 2 migrated the old `aggression`/`expansionism`/`diplomacy` fields onto the new axes (stored events are untouched, but re-simulating a migrated project gives a different future).
- **Sea travel** (`sea.py`): regions on different landmasses within `SimParams.sea_range` cells of open water are "sea-linked" (`SimContext.sea`; `SimContext.reach` = land neighbours + sea links). Crowded peoples with no free land may sail to an unclaimed coast; peoples can fight across a link (less likely than land rivals) and a victor's border includes sea links. The reducer treats sea settlements as recorded facts and does not re-check links, so changing `sea_range` later cannot invalidate saved history.
- **Diplomacy, trade, disasters** (all in `engine.py`, applied by `state.py`): alliances (max 3 per people; allies may join wars as separate pairwise wars, no cascade; betrayal only breaks the treaty), trade routes (capacity bonus, max 3 counted; closed by an explicit event before any war between the pair), and disasters (a global Poisson process; blast size is a *share of the map's regions*, never a fixed radius; unnoticeable ones go unrecorded; a meteor is the rare cataclysm; ruined regions, owned or not, are unsettleable until the recovery year the event itself records in `payload.ruins`, so changing `SimParams.ruin_years` cannot invalidate saved history). The reducer rejects a war between allies or traders, so the engine must emit the closing event first. Every time-varying structure has a scheduled `lapse`/`resolve`-style entry that must ignore itself if stale.
- **Editing history** (`edit.py`): `edit_event` / `delete_event` / `insert_event` / `reroll`, each with `mode="record"` (rewrite the record; refused unless the whole history still replays) or `mode="resimulate"` (keep everything before the edit, regenerate unpinned simulated events after it from the state at that moment, re-apply pinned/DM events and foundings as fixed facts via `_Engine.resume`). A pinned event that can no longer happen is replaced by a NOTE carrying `payload.warning == "skipped_pinned_event"` and the original event; it is returned in `EditResult.warnings`, shown in the log, and automatically retried on the next re-simulation. Edited/added events are pinned and `source="dm"`. The cut is by *position* (same-instant predecessors of the edited event stay in the past). Engine ids never collide with existing ones (`reserved_ids`). Editing is refused if `layout_status() == "changed"`.
- **HTTP API** (`api/`): `create_app(root)` serves everything under `/api`; projects are folders under `root` named by a validated slug (`ProjectStore.path` is the only way client input becomes a path). Each mutating call is load -> change -> save under that project's lock; bodies are size-limited (413) and require Content-Length; errors map to 400/404/409/413. Request JSON is turned into strict domain objects with `parse()` (JSON-mode validation); never pass decoded dicts straight into the strict dataclasses. Run with `uv run python -m mapsimulation.api --root worlds`.
- **Map generation and stamps** (`mapgen.py`, `stamps.py`): pure, seeded functions of their inputs (one `np.random.default_rng` each; no global RNG). A generated map is rendered to a palette PNG and stored as the project's ordinary map image, so nothing downstream knows it was generated. Stamps never touch the project: `POST .../terrain-stamp` returns the cells that would change and the UI saves them through the normal `terrain-corrections` flow (`Project.modified`, history guard). Generator output is capped (`MAX_DIMENSION`, at most 16 landmasses) so `build_regions` and sea links stay sane; changing a template changes the maps new projects get, not saved ones.
- **Export:** `history.export_markdown` (served at `GET /api/projects/{slug}/export.md`, button in the UI) renders the chronicle plus one section per people from display text, never stored.
- **Browser UI** (`src/mapsimulation/web/`): plain ES modules, no build step, served by `create_app` at `/`. `lib.js` holds the pure helpers (unit-tested by `tests/web/*.test.mjs`, run from `tests/test_web_lib.py`); `main.js` is the DOM glue. Insert user-supplied text with `textContent` only, never `innerHTML`. After any server change, call `applyChange(summary)` so regions, world state and log reload. `scripts/e2e.sh` drives the real UI in Chromium (not part of `check.sh`).
- **Test contexts have disasters off** (`make_ctx(disasters=True)` turns them on) so feature tests are not disturbed by volcanoes; the pinned reference run and the whole-history invariant tests turn them on.
- **Region ids are layout-specific.** Anything storing ids (events, chosen homelands) must also store `RegionMap.fingerprint()` (`Project.layout`); route map/seed/size/terrain edits through `Project.modified()`, never raw `dataclasses.replace`, and check `layout_status()` before trusting ids.
- Randomness: one `random.Random` per phase, seeded from strings like `f"{seed}:sim"`; iterate sets via `sorted(...)` so output is independent of `PYTHONHASHSEED` (a subprocess test enforces this).

## Conventions
- Full type annotations; pyright strict must be clean. No `# type: ignore` without a comment explaining why.
- Simulation must be deterministic: inject a seeded RNG (`random.Random(seed)` / `numpy.random.Generator`); no global randomness or wall-clock reads.
- Document the coordinate convention (axis order, origin, units) in the module that defines it, and follow it everywhere.
- Prefer small pure functions and immutable data (frozen dataclasses) for state; keep I/O at the edges.
- Every behavior change gets a test; use hypothesis for invariants.

- **API safety rules:** never let an exception become a 500 or echo user input in an error; bodies are limited while streaming (`SafetyMiddleware`); simulations are bounded by `MAX_STEPS` and a wall-clock budget (`SimulationTooLargeError`); mutations take a fail-fast per-project lock and heavy work a global slot; refuse to save anything larger than `MAX_JSON_BYTES`.

## Agentic workflow
1. Plan non-trivial work first (plan mode), then implement in small steps.
2. Hooks auto-format/lint edited files and block finishing while `scripts/check.sh` fails.
3. Before committing, run reviewers (as subagents): `code-reviewer` always; `simulation-reviewer` for simulation/geometry/RNG changes; `security-reviewer` for I/O or dependency changes. Address findings or explain why not.
4. Use `/code-review` on the branch before opening a PR. Commit on feature branches, not `main`.

## CI on every commit
- `.githooks/pre-commit` runs `scripts/check.sh` before each commit (enabled via `git config core.hooksPath .githooks`; run once after cloning). Never bypass with `--no-verify`.
- GitHub Actions runs the same script on every push to any branch and on PRs.
