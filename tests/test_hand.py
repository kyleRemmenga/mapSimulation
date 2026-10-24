"""The DM's hand: orders become valid events, and the future follows from them."""

import functools
from collections.abc import Callable
from dataclasses import replace

import pytest

from cartulary.edit import insert_event, new_event_id
from cartulary.hand import order_event, world_at
from cartulary.model import Event, EventKind, ProjectConfig
from cartulary.project import Project, ProjectError
from cartulary.sim.run import fill_peoples, simulate_project
from test_edit import QUIET
from test_sim_setup_run import project

K = EventKind


@functools.cache
def world() -> Project:
    config = ProjectConfig(
        name="hand", seed=5, target_cells_per_region=60, sim=QUIET, end_year=600.0
    )
    return simulate_project(fill_peoples(project(config=config), 3))


def order(
    p: Project,
    kind: str,
    time: float = 300.0,
    *,
    actors: tuple[str, ...] = (),
    region: int | None = None,
    disaster: str = "earthquake",
    severity: float = 0.5,
    gift: str | None = None,
    name: str | None = None,
) -> Event:
    return order_event(
        p,
        new_event_id(p),
        kind,
        time,
        actors=actors,
        region=region,
        disaster=disaster,
        severity=severity,
        gift=gift,
        name=name,
    )


def casualties(event: Event) -> dict[str, float]:
    found = event.payload["casualties"]
    assert isinstance(found, dict)
    return {k: float(v) for k, v in found.items() if isinstance(v, int | float)}


def owned_region(p: Project, time: float) -> tuple[int, str]:
    _, state = world_at(p, time)
    region = next(r for r, o in enumerate(state.owner) if o is not None)
    owner = state.owner[region]
    assert owner is not None
    return region, owner


def test_a_war_order_is_an_ordinary_war() -> None:
    p = world()
    a, b = (x.id for x in p.peoples[:2])
    event = order(p, "war", actors=(a, b))
    assert event.kind is K.WAR_DECLARED
    assert event.actors == (a, b)
    result = insert_event(p, event)
    assert any(e.id == event.id and e.pinned and e.source == "dm" for e in result.project.events)


def test_a_disaster_order_hurts_the_peoples_it_reaches_and_replays() -> None:
    p = world()
    region, owner = owned_region(p, 300.0)
    event = order(p, "disaster", region=region, disaster="earthquake", severity=0.9)
    assert event.kind is K.DISASTER
    assert owner in event.actors
    assert event.payload["casualties"]
    assert str(region) in event.payload["ruins"]  # pyright: ignore[reportOperatorIssue]
    result = insert_event(p, event)
    assert not result.warnings
    _, after = world_at(result.project, 300.0)
    _, before = world_at(p, 299.0)
    assert after.population_at(owner, 300.0) < before.population_at(owner, 299.0)


def test_a_disaster_order_is_deterministic() -> None:
    p = world()
    region, _ = owned_region(p, 300.0)
    assert order(p, "disaster", region=region, severity=0.7) == order(
        p, "disaster", region=region, severity=0.7
    )


def test_a_plague_hits_only_the_people_at_its_centre() -> None:
    p = world()
    region, owner = owned_region(p, 300.0)
    event = order(p, "disaster", region=region, disaster="plague", severity=0.6)
    assert event.actors == (owner,)
    assert event.payload["regions"] == []


def test_favour_shelters_a_people_from_an_ordered_disaster() -> None:
    p = world()
    region, owner = owned_region(p, 300.0)
    plain = order(p, "disaster", region=region, severity=0.8)
    blessed = replace(
        p, peoples=tuple(replace(x, favor=1.0) if x.id == owner else x for x in p.peoples)
    )
    kept = order(blessed, "disaster", region=region, severity=0.8)
    assert casualties(kept)[owner] < casualties(plain)[owner]


def test_alliance_then_breaking_it() -> None:
    p = world()
    a, b = (x.id for x in p.peoples[:2])
    allied = insert_event(p, order(p, "alliance", 200.0, actors=(a, b))).project
    broken = order(allied, "break_alliance", 201.0, actors=(a, b))
    assert broken.kind is K.TREATY_BROKEN
    insert_event(allied, broken)


def test_trade_orders_carry_their_action() -> None:
    p = world()
    a, b = (x.id for x in p.peoples[:2])
    assert order(p, "open_trade", actors=(a, b)).payload == {"action": "open"}
    assert order(p, "close_trade", actors=(a, b)).payload == {"action": "close"}


def test_a_vassalage_can_be_ordered_and_ended() -> None:
    p = world()
    a, b = (x.id for x in p.peoples[:2])
    bow = order(p, "vassalize", 200.0, actors=(a, b))
    assert (bow.kind, bow.actors, bow.payload["action"]) == (K.VASSAL, (a, b), "submit")
    bound = insert_event(p, bow).project
    # (a vassalage lapses of itself after a year or more, so the checks stay close to the order)
    assert world_at(bound, 200.5)[1].suzerain_of(b) == a
    freed = order(bound, "release_vassal", 200.5, actors=(a, b))
    assert freed.payload["action"] == "release"
    after = insert_event(bound, freed).project
    assert world_at(after, 200.6)[1].suzerain_of(b) is None


def test_vassalage_orders_that_cannot_happen_are_refused() -> None:
    p = world()
    a, b = (x.id for x in p.peoples[:2])
    with pytest.raises(ProjectError, match="not a vassal"):
        order(p, "release_vassal", 200.0, actors=(a, b))
    allied = insert_event(p, order(p, "alliance", 200.0, actors=(a, b))).project
    with pytest.raises(ProjectError, match="allied"):
        order(allied, "vassalize", 201.0, actors=(a, b))
    bound = insert_event(p, order(p, "vassalize", 200.0, actors=(a, b))).project
    with pytest.raises(ProjectError, match="already serves"):
        order(bound, "vassalize", 200.5, actors=(a, b))
    with pytest.raises(ProjectError, match="not a vassal"):
        order(bound, "release_vassal", 200.5, actors=(b, a))  # (the wrong way round)


def test_the_dm_can_crown_a_key_figure_and_end_their_reign() -> None:
    p = world()
    a = p.peoples[0].id
    crown = order(p, "crown_figure", 200.0, actors=(a,), gift="prophet", name="Ira")
    assert crown.kind is K.SUCCESSION
    assert crown.actors == (a,)
    figure: dict[str, object] = crown.payload["figure"]  # type: ignore[assignment]
    assert (figure["name"], figure["gift"], figure["renown"]) == ("Ira", "prophet", 0.8)
    assert crown.payload["reason"] == "heir"
    crowned = insert_event(p, crown).project
    placed = next(e for e in crowned.events if e.id == crown.id)
    assert placed.pinned
    ruler = world_at(crowned, 200.0)[1].rulers[a]
    assert (ruler.gift, ruler.name) == ("prophet", "Ira")
    # the figure's reign ends at the DM's order, with an ordinary heir
    end = order(crowned, "end_figure", 210.0, actors=(a,))
    heir: dict[str, object] = end.payload["figure"]  # type: ignore[assignment]
    assert "gift" not in heir
    assert end.payload["predecessor"] == ruler.id
    after = insert_event(crowned, end).project
    assert world_at(after, 210.0)[1].rulers[a].gift is None


def test_a_crowned_figure_gets_a_name_from_the_people_when_none_is_given() -> None:
    p = world()
    a = p.peoples[0].id
    first = order(p, "crown_figure", 200.0, actors=(a,), gift="builder")
    again = order_event(p, first.id, "crown_figure", 200.0, actors=(a,), gift="builder")
    assert first == again  # (no dice: the same order gives the same event)
    figure: dict[str, object] = first.payload["figure"]  # type: ignore[assignment]
    assert isinstance(figure["name"], str)
    assert figure["epithet"] in ("the Builder", "the Mason", "the Great", "the Founder of Cities")


def test_figure_orders_that_cannot_happen_are_refused() -> None:
    p = world()
    a, b = (x.id for x in p.peoples[:2])
    with pytest.raises(ProjectError, match="gift"):
        order(p, "crown_figure", 200.0, actors=(a,))
    with pytest.raises(ProjectError, match="gift"):
        order(p, "crown_figure", 200.0, actors=(a,), gift="wizard")
    with pytest.raises(ProjectError, match="one people"):
        order(p, "crown_figure", 200.0, actors=(a, b), gift="builder")
    with pytest.raises(ProjectError, match="no key figure"):
        order(p, "end_figure", 200.0, actors=(a,))  # (an ordinary ruler sits)
    with pytest.raises(ProjectError, match="name"):
        order(p, "crown_figure", 200.0, actors=(a,), gift="builder", name="x" * 200)


def test_bad_orders_are_refused() -> None:
    p = world()
    bad: list[Callable[[], Event]] = [
        lambda: order(p, "nonsense"),
        lambda: order(p, "war", actors=("only-one",)),
        lambda: order(p, "war", actors=("ghost", "other")),
        lambda: order(p, "disaster"),
        lambda: order(p, "disaster", region=10**6),
        lambda: order(p, "disaster", region=0, disaster="tsunami"),
        lambda: order(p, "disaster", region=0, severity=2.0),
    ]
    for case in bad:
        with pytest.raises(ProjectError):
            case()


def test_an_ordered_disaster_ruins_the_places_in_the_region_and_reseats_the_capital() -> None:
    p = world()
    _, state = world_at(p, 300.0)
    capital = next(pl for pl in state.places.values() if pl.kind == "capital" and pl.fell is None)
    event = order(p, "disaster", region=capital.region, severity=1.0)
    after = insert_event(p, event).project
    falls = [
        e
        for e in after.events
        if e.kind is K.PLACE and e.time == 300.0 and e.payload.get("action") == "fall"
    ]
    assert any(e.region == capital.region for e in falls)
    _, then = world_at(after, 301.0)
    assert then.places[capital.id].fell is not None


def test_a_war_between_the_same_people_is_refused() -> None:
    a = world().peoples[0].id
    with pytest.raises(ProjectError):
        order(world(), "war", actors=(a, a))


def test_an_extinction_order_ends_the_people() -> None:
    p = world()
    victim = p.peoples[0].id
    event = order(p, "extinction", actors=(victim,))
    assert event.kind is K.EXTINCTION
    after = insert_event(p, event).project
    _, state = world_at(after, 301.0)
    assert not state.is_alive(victim)
    with pytest.raises(ProjectError):
        order(p, "extinction", actors=(victim, p.peoples[1].id))
