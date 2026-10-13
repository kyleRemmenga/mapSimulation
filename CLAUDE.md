# mapSimulation

Python 3.12 map simulation. Managed with `uv`.

## Commands
- `./scripts/check.sh` — format check, lint, pyright (strict), pytest + coverage. **Must pass before finishing any task.** CI runs the same script.
- `uv run pytest tests/path::test_name` — single test
- `uv run ruff format . && uv run ruff check --fix .` — format / autofix
- `uv add <pkg>` / `uv add --dev <pkg>` — dependencies (never edit the lockfile by hand)

## Layout
- `src/mapsimulation/` — library code; `tests/` mirrors it.

## Conventions
- Full type annotations; pyright strict must be clean. No `# type: ignore` without a comment explaining why.
- Simulation must be deterministic: inject a seeded RNG (`random.Random(seed)` / `numpy.random.Generator`); no global randomness or wall-clock reads.
- Document the coordinate convention (axis order, origin, units) in the module that defines it, and follow it everywhere.
- Prefer small pure functions and immutable data (frozen dataclasses) for state; keep I/O at the edges.
- Every behavior change gets a test; use hypothesis for invariants.

## Agentic workflow
1. Plan non-trivial work first (plan mode), then implement in small steps.
2. Hooks auto-format/lint edited files and block finishing while `scripts/check.sh` fails.
3. Before committing, run reviewers (as subagents): `code-reviewer` always; `simulation-reviewer` for simulation/geometry/RNG changes; `security-reviewer` for I/O or dependency changes. Address findings or explain why not.
4. Use `/code-review` on the branch before opening a PR. Commit on feature branches, not `main`.

## CI on every commit
- `.githooks/pre-commit` runs `scripts/check.sh` before each commit (enabled via `git config core.hooksPath .githooks`; run once after cloning). Never bypass with `--no-verify`.
- GitHub Actions runs the same script on every push to any branch and on PRs.
