"""Run a whole simulation for a ``Project``."""

import random

from mapsimulation.project import Project, ProjectError
from mapsimulation.sim.engine import simulate
from mapsimulation.sim.setup import assign_homes, generate_peoples
from mapsimulation.sim.state import SimContext

MAX_SPAN_YEARS = 100_000
MAX_PEOPLES = 1_000


def fill_peoples(project: Project, count: int) -> Project:
    """Add ``count`` randomly generated peoples (deterministic for the project's seed)."""
    if count < 0:
        msg = "count must not be negative"
        raise ProjectError(msg)
    if len(project.all_peoples()) + count > MAX_PEOPLES:
        msg = f"a world holds at most {MAX_PEOPLES} peoples"
        raise ProjectError(msg)
    rng = random.Random(f"{project.config.seed}:fill:{len(project.peoples)}")
    extra = generate_peoples(count, project.all_peoples(), rng)
    return project.evolve(peoples=(*project.peoples, *extra))


def simulate_project(project: Project) -> Project:
    """Simulate history from ``start_year`` to ``end_year`` and return the project with it.

    Peoples without a chosen homeland get one for this run only: generated homelands are
    *not* written back to ``People.home_region`` (which means "the DM chose this"), so
    clearing the events and changing the seed re-rolls them. A people's homeland is the
    region of its founding event (see ``history.homelands``). The project must have no
    history yet; editing and re-running existing history is a separate operation.
    """
    if project.events:
        msg = "project already has history"
        raise ProjectError(msg)
    if not project.peoples:
        msg = "add at least one people before simulating"
        raise ProjectError(msg)
    config = project.config
    if config.end_year - config.start_year > MAX_SPAN_YEARS:
        msg = f"simulated span is limited to {MAX_SPAN_YEARS:,} years"
        raise ProjectError(msg)
    project.validate_references()  # DM-chosen homelands must exist on the current layout
    regions = project.region_map()
    ctx = SimContext(regions, {p.id: p for p in project.peoples}, config.sim)
    seed = config.seed
    homes = assign_homes(project.peoples, ctx, random.Random(f"{seed}:homes"))
    result = simulate(
        ctx,
        homes,
        rng=random.Random(f"{seed}:sim"),
        disaster_rng=random.Random(f"{seed}:disasters"),
        lore_rng=random.Random(f"{seed}:lore"),
        fate_rng=random.Random(f"{seed}:fate"),
        start=config.start_year,
        end=config.end_year,
    )
    return project.evolve(events=result.events, layout=regions.fingerprint())
