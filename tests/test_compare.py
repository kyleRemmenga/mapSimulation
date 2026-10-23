"""The numbers the timeline comparison puts side by side."""

import functools

from mapsimulation.compare import timeline_stats
from mapsimulation.hand import world_at
from mapsimulation.model import Event, EventKind, ProjectConfig
from mapsimulation.project import Project
from mapsimulation.sim.run import fill_peoples, simulate_project
from test_edit import QUIET
from test_sim_setup_run import project

K = EventKind


@functools.cache
def world() -> Project:
    config = ProjectConfig(
        name="compare", seed=5, target_cells_per_region=60, sim=QUIET, end_year=300.0
    )
    return simulate_project(fill_peoples(project(config=config), 3))


def stats_with(*extra: Event) -> dict[str, int]:
    p = world()
    p = p.evolve(events=(*p.events, *extra))
    _, state = world_at(world(), 300.0)
    return timeline_stats(p, state, 300.0)["counts"]


def vassal_event(action: str, n: int) -> Event:
    a, b = (x.id for x in world().peoples[:2])
    return Event(id=f"x{n}", time=299.0, kind=K.VASSAL, actors=(a, b), payload={"action": action})


def test_vassalages_count_submissions_only() -> None:
    base = stats_with()["vassalages"]  # (the quiet world may hold some of its own)
    both = stats_with(vassal_event("submit", 1), vassal_event("release", 2))
    assert both["vassalages"] == base + 1
