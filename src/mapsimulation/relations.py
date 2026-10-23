"""Relationships between peoples, derived from the event list and a replayed world state.

Nothing here is stored. The lifetime tallies (wars fought, who won them, treaties sworn and
broken, routes opened) are folded from the events; whether a pair is *currently* at war, allied or
trading comes from the replayed ``WorldState`` (extinctions and collapses end relations without
an event of their own, so only the reducer knows).
"""

from collections.abc import Iterable
from dataclasses import dataclass, field

from mapsimulation.lore import lore_of
from mapsimulation.model import Event, EventKind
from mapsimulation.sim.state import WorldState, pair_key


@dataclass
class Relation:
    """Everything between two peoples; ``a`` sorts before ``b`` so a pair has one record."""

    a: str
    b: str
    at_war: bool = False
    allied: bool = False
    trading: bool = False
    suzerain: str | None = None  # whichever of the two now rules the other as its vassal
    wars: int = 0
    wins: dict[str, int] = field(default_factory=lambda: {})
    stalemates: int = 0
    alliances: int = 0
    vassalages: int = 0  # times one of them bowed to the other
    betrayals: dict[str, int] = field(default_factory=lambda: {})  # betrayer -> times
    routes: int = 0
    war_name: str | None = None  # of the war now open between them, when its events name it
    war_cause: str | None = None
    kinship: float = 0.0  # 1 the same culture, 0.5 related cultures, 0 strangers (as of ``state``)
    bond: float = 0.0  # 1 the same faith, -1 a heresy, -0.5 other faiths, 0 if either has none
    first_contact: float | None = None
    last_contact: float | None = None
    event_ids: list[str] = field(default_factory=lambda: [])

    def touch(self, event: Event) -> None:
        if self.first_contact is None:
            self.first_contact = event.time
        self.last_contact = event.time
        self.event_ids.append(event.id)


def relations(
    events: Iterable[Event], state: WorldState, people: str | None = None
) -> list[Relation]:
    """Relations for every pair that ever dealt with each other (or only those of ``people``).

    ``events`` must be chronological and already cut at the time ``state`` was replayed to.
    """
    found: dict[frozenset[str], Relation] = {}
    dealings = (
        EventKind.WAR_DECLARED,
        EventKind.WAR_ENDED,
        EventKind.ALLIANCE,
        EventKind.TREATY_BROKEN,
        EventKind.TRADE,
        EventKind.VASSAL,
    )

    for event in events:
        if len(event.actors) != 2 or event.actors[0] == event.actors[1]:
            continue
        kind = event.kind
        payload = event.payload
        civil_war = kind == EventKind.SPLIT and payload.get("cause") == "civil_war"
        if kind not in dealings and not civil_war:
            continue  # a peaceful secession, a disaster or an expansion is no dealing
        key = pair_key(*event.actors)
        if key not in found:
            a, b = sorted(key)
            found[key] = Relation(a, b)
        rel = found[key]
        if kind == EventKind.WAR_DECLARED or civil_war:
            rel.wars += 1  # a civil war opens with the split itself
            lore_ = lore_of(payload)
            rel.war_name = lore_.get("name")
            rel.war_cause = "secession" if civil_war else lore_.get("cause")
        elif kind == EventKind.WAR_ENDED:
            rel.war_name = rel.war_cause = None
            winner = payload.get("winner")
            if payload.get("outcome") == "stalemate" or not isinstance(winner, str):
                rel.stalemates += 1
            else:
                rel.wins[winner] = rel.wins.get(winner, 0) + 1
        elif kind == EventKind.ALLIANCE:
            rel.alliances += 1
        elif kind == EventKind.TREATY_BROKEN and payload.get("reason") == "betrayal":
            betrayer = event.actors[0]  # the engine emits (betrayer, victim)
            rel.betrayals[betrayer] = rel.betrayals.get(betrayer, 0) + 1
        elif kind == EventKind.TRADE and payload.get("action") == "open":
            rel.routes += 1
        elif kind == EventKind.VASSAL and payload.get("action") == "submit":
            rel.vassalages += 1
        rel.touch(event)  # (an ended treaty or closed route is still contact)

    for key, rel in found.items():
        rel.at_war = key in state.wars
        rel.kinship = state.kinship(rel.a, rel.b)
        rel.bond = state.bond(rel.a, rel.b)
        if not rel.at_war:
            rel.war_name = rel.war_cause = None  # (an extinction can end a war without an event)
        rel.allied = key in state.alliances
        rel.trading = key in state.trade
        if state.suzerain_of(rel.b) == rel.a:
            rel.suzerain = rel.a
        elif state.suzerain_of(rel.a) == rel.b:
            rel.suzerain = rel.b
    chosen = [r for r in found.values() if people is None or people in (r.a, r.b)]
    return sorted(chosen, key=lambda r: (r.a, r.b))
