"""Side-by-side numbers for two timelines of one world (derived from events, nothing stored)."""

from collections import Counter
from typing import Any, Protocol

from cartulary.model import Event, EventKind, People
from cartulary.sim.state import WorldState


class StatsWorld(Protocol):
    """What the numbers need of a world: ``Project`` and the planet's ``Planet`` both fit."""

    @property
    def events(self) -> tuple[Event, ...]: ...

    def all_peoples(self) -> tuple[People, ...]: ...


# the event kinds worth counting, as (label, kind): what a DM compares two histories by
_COUNTED: tuple[tuple[str, EventKind], ...] = (
    ("wars", EventKind.WAR_DECLARED),
    ("alliances", EventKind.ALLIANCE),
    ("trade routes", EventKind.TRADE),
    ("treaties broken", EventKind.TREATY_BROKEN),
    ("disasters", EventKind.DISASTER),
    ("splits", EventKind.SPLIT),
    ("collapses", EventKind.COLLAPSE),
    ("peoples lost", EventKind.EXTINCTION),
    ("places raised or lost", EventKind.PLACE),
)


def timeline_stats(project: StatsWorld, state: WorldState, at: float) -> dict[str, Any]:
    """Counts of the notable events, and how each people stands at ``at``.

    ``state`` is the replayed world at ``at``. Peoples are listed by name (born ones included),
    so two timelines of one project line up by people.
    """
    seen = Counter(e.kind for e in project.events)
    # (a release is the end of a vassalage, not another one, so only the submissions count)
    vassalages = sum(
        1
        for e in project.events
        if e.kind == EventKind.VASSAL and e.payload.get("action") == "submit"
    )
    # (a key figure is a gifted ruler: count the successions that carry a gift)
    figures = sum(
        1
        for e in project.events
        if e.kind == EventKind.SUCCESSION
        and isinstance(e.payload.get("figure"), dict)
        and e.payload["figure"].get("gift") is not None  # type: ignore[union-attr]  # (a dict)
    )
    total = max(1, len(state.owner))
    peoples = [
        {
            "id": p.id,
            "name": p.name,
            "alive": bool(state.peoples[p.id].alive) if p.id in state.peoples else False,
            "population": round(state.population_at(p.id, at)) if p.id in state.peoples else 0,
            "regions": len(state.regions_of.get(p.id, ())),
            "share": round(len(state.regions_of.get(p.id, ())) / total, 3),
        }
        for p in project.all_peoples()
    ]
    return {
        "events": len(project.events),
        "counts": {
            **{label: seen[kind] for label, kind in _COUNTED},
            "vassalages": vassalages,
            "key figures": figures,
        },
        "alive": sum(1 for p in peoples if p["alive"]),
        "peoples": peoples,
    }
