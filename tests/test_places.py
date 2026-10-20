"""Named places: the place event, how places arise and fall, and how they are read back."""

import random
from dataclasses import replace

import numpy as np
import pytest
from pydantic import JsonValue

from mapsimulation import lore
from mapsimulation.mapgrid import Terrain
from mapsimulation.model import Event, EventKind, SimParams
from mapsimulation.sim.engine import SimResult, _Engine, simulate  # pyright: ignore[reportPrivateUsage]
from mapsimulation.sim.setup import assign_homes
from mapsimulation.sim.state import InvalidEventError, WorldState
from sim_helpers import make_ctx, make_event, make_event_with, make_people

K = EventKind


def founded() -> WorldState:
    ctx = make_ctx(width=30, height=10, target=30, peoples=tuple(make_people(p) for p in "abcd"))
    state = WorldState(ctx, 0.0)
    for i, pid in enumerate("abcd"):
        state.apply(make_event(K.FOUNDING, (pid,), region=i, population=100))
    return state


def place(
    pid: str,
    ident: str,
    region: int,
    kind: str = "city",
    *,
    name: str | None = None,
    time: float = 0.5,
) -> Event:
    body: dict[str, JsonValue] = {"id": ident, "name": name or ident.title(), "kind": kind}
    event = make_event_with(K.PLACE, (pid,), time, {"action": "found", "place": body})
    return replace(event, region=region)


def fall(
    ident: str, region: int, cause: str = "war", *, time: float = 5.0, actors: tuple[str, ...] = ()
) -> Event:
    event = make_event_with(
        K.PLACE, actors, time, {"action": "fall", "place_id": ident, "cause": cause}
    )
    return replace(event, region=region)


# ---- the reducer ------------------------------------------------------------------------------


def test_a_place_is_founded_and_later_falls_and_stays_on_the_books() -> None:
    state = founded()
    state.apply(place("a", "p1", 0, "capital", name="Dorlahold"))
    here = state.places["p1"]
    assert (here.name, here.kind, here.region, here.founder, here.founded) == (
        "Dorlahold",
        "capital",
        0,
        "a",
        0.5,
    )
    assert here.fell is None
    assert state.standing_in(0) == [here]
    state.apply(fall("p1", 0, "disaster", time=9.0))
    ruin = state.places["p1"]
    assert (ruin.fell, ruin.fell_cause) == (9.0, "disaster")
    assert state.standing_in(0) == []
    assert state.places_in(0) == [ruin]  # a ruin is still a place the region remembers


def test_who_holds_a_place_is_whoever_owns_its_region_not_its_founder() -> None:
    state = founded()
    state.apply(place("a", "p1", 0))
    assert state.owner[0] == "a"
    state.apply(make_event(K.EXTINCTION, ("a",), time=2.0))
    assert state.owner[0] is None  # abandoned: nobody holds it now
    assert state.places["p1"].founder == "a"  # but the history of who founded it is kept
    assert state.standing_in(0)  # and it has not fallen by itself


@pytest.mark.parametrize(
    "bad",
    [
        {"action": "build", "place": {"id": "x", "name": "X", "kind": "city"}},
        {"action": "found"},
        {"action": "found", "place": None},
        {"action": "found", "place": {"id": "bad id", "name": "X", "kind": "city"}},
        {"action": "found", "place": {"id": 5, "name": "X", "kind": "city"}},
        {"action": "found", "place": {"id": "x", "name": "", "kind": "city"}},
        {"action": "found", "place": {"id": "x", "name": "N" * 500, "kind": "city"}},
        {"action": "found", "place": {"id": "x", "name": "X", "kind": "palace"}},
        {"action": "found", "place": {"id": "x", "name": "X", "kind": []}},
        {"action": "found", "place": {"id": "x", "name": "X"}},
    ],
)
def test_a_malformed_place_is_rejected_and_changes_nothing(bad: dict[str, object]) -> None:
    state = founded()
    before = state.snapshot()
    with pytest.raises(InvalidEventError):
        state.apply(replace(make_event_with(K.PLACE, ("a",), 1.0, bad), region=0))
    assert state.snapshot() == before


def test_a_place_needs_a_region_on_the_map_a_living_founder_and_a_new_id() -> None:
    state = founded()
    body: dict[str, object] = {"action": "found", "place": {"id": "x", "name": "X", "kind": "city"}}
    for region in (None, len(state.owner)):
        with pytest.raises(InvalidEventError, match="region"):
            state.apply(replace(make_event_with(K.PLACE, ("a",), 1.0, body), region=region))
    with pytest.raises(InvalidEventError, match="not a living people"):
        state.apply(place("zzz", "x", 0))
    with pytest.raises(InvalidEventError):  # exactly one founder
        state.apply(replace(make_event_with(K.PLACE, ("a", "b"), 1.0, body), region=0))
    state.apply(place("a", "x", 0))
    with pytest.raises(InvalidEventError, match="already exists"):
        state.apply(place("b", "x", 1, time=1.0))
    assert set(state.places) == {"x"}


def test_a_region_holds_only_so_many_places() -> None:
    state = founded()
    for n in range(lore.MAX_PLACES_PER_REGION):
        state.apply(place("a", f"p{n}", 0, time=0.5 + n * 0.01))
    with pytest.raises(InvalidEventError, match="already holds"):
        state.apply(place("a", "one-too-many", 0, time=2.0))
    state.apply(place("b", "elsewhere", 1, time=2.0))  # other regions are unaffected


@pytest.mark.parametrize(
    ("ident", "region", "cause", "actors"),
    [
        ("nope", 0, "war", ()),  # unknown place
        ("p1", 1, "war", ()),  # wrong region
        ("p1", 0, "boredom", ()),  # unknown cause
        ("p1", 0, "war", ("a", "b")),  # too many actors
    ],
)
def test_a_malformed_fall_is_rejected_and_changes_nothing(
    ident: str, region: int, cause: str, actors: tuple[str, ...]
) -> None:
    state = founded()
    state.apply(place("a", "p1", 0))
    before = state.snapshot()
    with pytest.raises(InvalidEventError):
        state.apply(fall(ident, region, cause, time=5.0, actors=actors))
    assert state.snapshot() == before


def test_a_place_can_fall_only_once() -> None:
    state = founded()
    state.apply(place("a", "p1", 0))
    state.apply(fall("p1", 0, "war", time=5.0, actors=("a",)))
    with pytest.raises(InvalidEventError, match="already fallen"):
        state.apply(fall("p1", 0, "disaster", time=6.0))
    assert state.places["p1"].fell_cause == "war"


def test_places_are_copied_and_show_in_snapshots() -> None:
    state = founded()
    state.apply(place("a", "p1", 0))
    clone = state.copy()
    clone.apply(fall("p1", 0, time=5.0))
    assert state.places["p1"].fell is None
    assert clone.places["p1"].fell == 5.0
    assert clone.snapshot() != state.snapshot()
    again = founded()
    again.apply(place("a", "p1", 0))
    assert again.snapshot() == state.snapshot()


# ---- generators and folds ---------------------------------------------------------------------


def test_place_names_are_unique_deterministic_and_fit_their_kind() -> None:
    def names(kind: str) -> list[str]:
        rng, taken = random.Random(4), set[str]()
        return [lore.place_name(rng, ["c1"], kind, taken) for _ in range(80)]

    for kind, suffixes in (
        ("port", ("port", "haven", "mouth", "wharf", "bay")),
        ("fortress", ("keep", "hold", "wall", "gate", "watch")),
    ):
        made = names(kind)
        assert made == names(kind)
        assert len(set(made)) == len(made)
        assert all(n.endswith(suffixes) and n[0].isupper() for n in made)
    holy = names("holy_site")
    assert len(set(holy)) == len(holy)
    words = ("Sanctum", "Temple", "Minster", "Fane", "Shrine", "Kirk")
    assert all(len(n.split()) == 2 and n.split()[1] in words for n in holy)  # "Quenorald Sanctum"


def test_places_of_one_culture_sound_alike() -> None:
    def roots(chain: list[str]) -> set[str]:
        rng, taken = random.Random(1), set[str]()
        return {lore.place_name(rng, chain, "city", taken)[:2] for _ in range(60)}

    assert roots(["c1"]) != roots(["c2"])  # a culture's palette, not chance, decides the sounds


def test_monument_battlefield_and_repeated_names() -> None:
    made = {lore.monument_name(random.Random(n), "Doric II") for n in range(40)}
    assert len(made) > 5
    assert all(m.endswith(" of Doric II") for m in made)
    assert all(m.split(" of ")[0] in lore._MONUMENTS for m in made)  # pyright: ignore[reportPrivateUsage]
    assert lore.battlefield_name("the Battle of the Red Ford") == "Battle of the Red Ford"
    assert lore.battlefield_name("the Siege of Ashgate") == "Siege of Ashgate"
    assert lore.battlefield_name("") == ""
    used = {"Battle of X"}
    assert lore.unique_name("Battle of Y", used) == "Battle of Y"
    assert lore.unique_name("Battle of X", used) == "Second Battle of X"
    assert lore.unique_name("Battle of X", used) == "Third Battle of X"
    assert used == {"Battle of X", "Battle of Y", "Second Battle of X", "Third Battle of X"}


def test_a_name_is_never_longer_than_the_reducer_accepts_even_when_repeated() -> None:
    taken: set[str] = set()
    long_name = "Tower of " + "Z" * 300
    made = [lore.unique_name(long_name, taken) for _ in range(30)]
    assert all(0 < len(m) <= lore.MAX_NAME for m in made)
    assert len(set(made)) == len(made)  # still told apart once cut
    assert made[1].startswith("Second ")
    state = founded()
    for n, name in enumerate(made[:8]):
        state.apply(place("a", f"p{n}", n % 2, name=name, time=0.5 + n * 0.01))  # accepted whole


def test_places_founded_lists_a_repeated_id_once() -> None:
    events = [
        place("a", "p1", 0, name="First", time=0.0),
        place("a", "p1", 1, name="Again", time=1.0),
    ]
    (only,) = lore.places_founded(events, "a")
    assert only["name"] == "First"


def test_places_founded_folds_foundings_and_falls_and_skips_junk() -> None:
    events = [
        place("a", "p1", 0, "capital", name="Dorlahold", time=0.0),
        place("b", "p2", 1, "city", time=1.0),
        place("a", "p3", 2, "port", time=2.0),
        fall("p1", 0, "disaster", time=9.0, actors=("a",)),
        fall("p3", 2, "nonsense", time=10.0),
        fall("p1", 0, "war", time=11.0),  # (it cannot fall twice: the first stands)
        replace(
            make_event_with(K.PLACE, ("a",), 3.0, {"action": "found", "place": "no"}), region=0
        ),
        replace(
            make_event_with(K.PLACE, ("a",), 3.0, {"action": "found", "place": {"id": 5}}), region=0
        ),
        make_event_with(
            K.PLACE,
            ("a",),
            3.0,
            {"action": "found", "place": {"id": "x", "name": "X", "kind": "city"}},
        ),
    ]
    mine = lore.places_founded(events, "a")
    first, second = mine
    assert (first["name"], first["kind"], first["founded"], first["fell"], first["cause"]) == (
        "Dorlahold",
        "capital",
        0.0,
        9.0,
        "disaster",
    )
    assert (second["id"], second["fell"], second["cause"]) == ("p3", 10.0, None)  # (junk cause)
    assert [p["id"] for p in lore.places_founded(events, "b")] == ["p2"]
    assert lore.places_founded(events, "zzz") == []


# ---- the engine -------------------------------------------------------------------------------


def busy_run(seed: int = 7, params: SimParams | None = None, end: float = 1500.0) -> SimResult:
    peoples = tuple(
        make_people(f"p{i}", belligerence=0.4 + 0.1 * i, martial=0.4 + 0.1 * i) for i in range(5)
    )
    ctx = make_ctx(
        width=40, height=30, target=40, peoples=peoples, disasters=True, splits=True, params=params
    )
    homes = assign_homes(peoples, ctx, random.Random(seed))
    return simulate(
        ctx,
        homes,
        rng=random.Random(seed),
        start=0.0,
        end=end,
        lore_rng=random.Random(f"{seed}:lore"),
        fate_rng=random.Random(f"{seed}:fate"),
    )


def body(e: Event) -> dict[str, JsonValue]:
    found = e.payload["place"]
    assert isinstance(found, dict)
    return found


def json_dict(value: JsonValue | None) -> dict[str, JsonValue]:
    assert isinstance(value, dict)
    return value


def json_list(value: JsonValue | None) -> list[JsonValue]:
    assert isinstance(value, list)
    return value


def foundings(events: tuple[Event, ...]) -> list[Event]:
    return [e for e in events if e.kind == K.PLACE and e.payload["action"] == "found"]


def falls(events: tuple[Event, ...]) -> list[Event]:
    return [e for e in events if e.kind == K.PLACE and e.payload["action"] == "fall"]


def test_every_starting_people_founds_a_capital_in_its_homeland_at_the_start() -> None:
    events = busy_run(end=1.0).events
    homeland = {e.actors[0]: e.region for e in events if e.kind == K.FOUNDING}
    capitals = {e.actors[0]: e for e in foundings(events) if body(e)["kind"] == "capital"}
    assert set(capitals) == set(homeland)
    for pid, e in capitals.items():
        assert e.region == homeland[pid]
        assert e.time == 0.0


def test_a_people_born_of_a_split_names_a_seat_of_power_unless_it_already_holds_one() -> None:
    births = seated = inherited = 0
    for seed in range(1, 8):
        result = busy_run(seed=seed)
        events = result.events
        state = WorldState(result.state.ctx, 0.0)
        for i, e in enumerate(events):
            state.apply(e)
            if e.kind not in (K.SPLIT, K.COLLAPSE):
                continue
            same_time = [x for x in events[i + 1 :] if x.time == e.time]
            for child in e.actors[1:]:
                owned = sorted(state.regions_of[child])
                already = any(
                    p.kind in lore.SETTLEMENT_KINDS for r in owned for p in state.standing_in(r)
                )
                capitals = [
                    x
                    for x in same_time
                    if x.kind == K.PLACE
                    and x.actors == (child,)
                    and x.payload["action"] == "found"
                    and body(x)["kind"] == "capital"
                ]
                births += 1
                assert bool(capitals) == (not already)  # a seat of power exactly when it had none
                if capitals:
                    assert capitals[0].region == owned[0]  # in its first region
                    seated += 1
                else:
                    inherited += 1
    assert births > 5
    assert seated > 0
    assert inherited > 0


def test_names_and_ids_are_unique_and_every_place_is_in_its_cap_and_on_the_map() -> None:
    result = busy_run()
    made = foundings(result.events)
    assert len(made) > 15
    assert len({str(body(e)["id"]) for e in made}) == len(made)
    assert len({str(body(e)["name"]) for e in made}) == len(made)
    assert all(str(body(e)["id"]).startswith("plc-") for e in made)
    per_region: dict[int, int] = {}
    for e in made:
        assert e.region is not None
        per_region[e.region] = per_region.get(e.region, 0) + 1
    assert max(per_region.values()) <= lore.MAX_PLACES_PER_REGION


def varied_run(seed: int) -> SimResult:
    """A world with mountains and a channel of water (so there are coasts and sea links)."""
    cells = np.full((30, 50), int(Terrain.PLAINS), dtype=np.uint8)
    cells[:, 24:27] = int(Terrain.WATER)  # a channel splitting two landmasses
    cells[0:10, 0:12] = int(Terrain.MOUNTAIN)
    cells[20:30, 30:45] = int(Terrain.MOUNTAIN)
    peoples = tuple(
        make_people(f"p{i}", belligerence=0.5, martial=0.5, ambition=0.9, seafaring=0.9)
        for i in range(5)
    )
    ctx = make_ctx(cells, peoples=peoples, target=40, disasters=True, splits=True)
    homes = assign_homes(peoples, ctx, random.Random(seed))
    return simulate(
        ctx,
        homes,
        rng=random.Random(seed),
        start=0.0,
        end=1500.0,
        lore_rng=random.Random(f"{seed}:lore"),
        fate_rng=random.Random(f"{seed}:fate"),
    )


def test_all_kinds_of_place_turn_up_and_fit_the_land_they_stand_on() -> None:
    kinds: set[str] = set()
    for seed in range(1, 8):
        result = varied_run(seed)
        regions = result.state.ctx.regions.regions
        for e in foundings(result.events):
            kind = str(body(e)["kind"])
            kinds.add(kind)
            assert e.region is not None
            land = regions[e.region]
            if kind == "port":
                assert land.coastal  # a port stands on a coast
            if kind == "fortress":
                assert land.dominant_terrain == Terrain.MOUNTAIN
    assert kinds == set(lore.PLACE_KINDS)


def test_every_settlement_by_sea_is_a_port() -> None:
    voyages = 0
    for seed in range(1, 8):
        events = varied_run(seed).events
        for i, e in enumerate(events):
            if e.kind == K.EXPANSION and e.payload.get("by_sea"):
                voyages += 1
                after = [x for x in events[i + 1 : i + 4] if x.kind == K.PLACE and x.time == e.time]
                assert any(
                    body(x)["kind"] == "port" and x.region == e.region and x.actors == e.actors
                    for x in after
                )
    assert voyages > 0


def test_a_disaster_ruins_every_standing_place_in_a_ruined_region_and_no_other() -> None:
    checked = 0
    for seed in range(1, 12):
        events = busy_run(seed=seed).events
        standing: dict[str, int] = {}
        kind_of: dict[str, str] = {}
        for i, e in enumerate(events):
            if e.kind == K.PLACE and e.payload["action"] == "found":
                standing[str(body(e)["id"])] = int(e.region or 0)
                kind_of[str(body(e)["id"])] = str(body(e)["kind"])
            if e.kind == K.PLACE and e.payload["action"] == "fall":
                standing.pop(str(e.payload["place_id"]), None)
            ruins = e.payload.get("ruins")
            if e.kind != K.DISASTER or not isinstance(ruins, dict) or not ruins:
                continue
            ruined = {int(r) for r in ruins}
            after = [x for x in events[i + 1 : i + 40] if x.time == e.time and x.kind == K.PLACE]
            fell = {str(x.payload["place_id"]) for x in after if x.payload["action"] == "fall"}
            doomed = {
                pid for pid, r in standing.items() if r in ruined and kind_of[pid] != "battlefield"
            }
            assert fell == doomed
            assert all(
                x.payload["cause"] == "disaster" for x in after if x.payload["action"] == "fall"
            )
            checked += len(doomed)
    assert checked > 0


def test_decisive_wars_leave_a_battlefield_at_the_battle_and_conquests_sack_cities() -> None:
    fields = sacks = 0
    for seed in range(1, 12):
        events = busy_run(seed=seed).events
        by_time: dict[float, list[Event]] = {}
        for e in events:
            if e.kind == K.PLACE:
                by_time.setdefault(e.time, []).append(e)
        for e in events:
            battle = e.payload.get("battle") if e.kind == K.WAR_ENDED else None
            if not isinstance(battle, dict):
                continue
            name = lore.battlefield_name(str(battle["name"]))
            here = by_time.get(e.time, [])
            if any(
                p.payload["action"] == "found"
                and body(p)["kind"] == "battlefield"
                and body(p)["name"] == name
                and p.region == battle["region"]
                for p in here
            ):
                fields += 1
            taken = [
                r
                for w in events
                if w.kind == K.WAR_ENDED and w.time == e.time  # (allied wars end together)
                for r in json_list(w.payload["regions_taken"])
            ]
            for p in here:
                if p.payload["action"] == "fall" and p.payload["cause"] == "war":
                    assert p.region in taken  # only conquered land is sacked
                    sacks += 1
    assert fields > 3
    assert sacks > 0


def test_a_monument_is_named_for_the_ruler_and_only_a_repeat_gets_an_ordinal() -> None:
    seen = repeats = 0
    ordinals = ("Second ", "Third ", "Fourth ", "Fifth ")
    for seed in range(1, 12):
        events = busy_run(seed=seed).events
        ruler: dict[str, str] = {}
        used: set[str] = set()
        for e in events:
            if e.kind == K.SUCCESSION:
                figure = json_dict(e.payload["figure"])
                ruler[e.actors[0]] = lore.figure_title(
                    {"name": figure["name"], "number": figure.get("number")}
                )
            if e.kind == K.PLACE and e.payload["action"] == "found":
                name = str(body(e)["name"])
                if body(e)["kind"] == "monument":
                    base = name.removeprefix(next((o for o in ordinals if name.startswith(o)), ""))
                    assert base.endswith(f" of {ruler[e.actors[0]]}")
                    assert base.split(" of ")[0] in lore._MONUMENTS  # pyright: ignore[reportPrivateUsage]
                    if name != base:  # an ordinal means that name really was taken already
                        assert base in used
                        repeats += 1
                    else:
                        assert name not in used
                    seen += 1
                used.add(name)
    assert seen > 10
    assert repeats < seen / 2  # most monuments are first of their name (not "Second ...")


def test_a_ruler_with_a_very_long_name_can_raise_monuments_without_breaking_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mapsimulation.sim.engine as engine_module

    monkeypatch.setattr(engine_module, "_MONUMENT", 1.0)
    ctx = make_ctx(width=30, height=10, target=40, peoples=(make_people("a"),))
    engine = _Engine(ctx, random.Random(1), 0.0, 100.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=500))
    figure = {"id": "f1", "name": "N" * 118, "epithet": "the Unnamably Long", "number": 12}
    engine.state.apply(
        make_event_with(K.SUCCESSION, ("a",), 1.0, {"figure": figure, "reason": "founding"})
    )
    for n in range(20):
        engine._maybe_monument("a", 2.0 + n * 0.01)  # pyright: ignore[reportPrivateUsage]
    names = [str(body(e)["name"]) for e in foundings(tuple(engine.events))]
    assert names
    assert all(len(n) <= lore.MAX_NAME for n in names)  # (the reducer applied every one)
    assert len(set(names)) == len(names)


def test_a_new_faith_may_have_a_holy_site_in_the_lands_of_its_people() -> None:
    sites = 0
    for seed in range(1, 8):
        events = busy_run(seed=seed).events
        for i, e in enumerate(events):
            if e.kind == K.FAITH and e.payload["action"] in ("found", "schism"):
                near = [x for x in events[i + 1 : i + 6] if x.kind == K.PLACE and x.time == e.time]
                for x in near:
                    if x.payload["action"] == "found" and body(x)["kind"] == "holy_site":
                        assert x.actors == e.actors
                        sites += 1
    assert sites > 0


def test_the_story_is_flavour_and_never_reaches_the_odds() -> None:
    from test_sim_hardening import decisions_digest, digest

    peoples = tuple(make_people(f"p{i}", belligerence=0.5, martial=0.5) for i in range(5))

    def run(lore_seed: str) -> SimResult:
        ctx = make_ctx(width=40, height=30, target=40, peoples=peoples, disasters=True, splits=True)
        homes = assign_homes(peoples, ctx, random.Random(3))
        return simulate(
            ctx,
            homes,
            rng=random.Random(3),
            start=0.0,
            end=1500.0,
            lore_rng=random.Random(lore_seed),
            fate_rng=random.Random("fixed"),
        )

    one, two = run("a"), run("b")
    assert decisions_digest(one.events) == decisions_digest(two.events)
    assert digest(one.events) != digest(two.events)  # (the names differ)


def resumed_world(
    placed: list[Event], extra_state: list[Event] | None = None
) -> tuple[SimResult, _Engine]:
    ctx = make_ctx(width=30, height=10, target=40, peoples=tuple(make_people(p) for p in "abc"))
    state = WorldState(ctx, 0.0)
    past = [make_event(K.FOUNDING, (pid,), region=i, population=500) for i, pid in enumerate("abc")]
    for e in [*past, *(extra_state or placed)]:
        state.apply(e)
    engine = _Engine(ctx, random.Random(1), 0.0, 5.0)
    return engine.resume(
        state, from_time=0.0, reserved_ids=set(), forced=[], past=[*past, *placed]
    ), engine


def test_a_resumed_run_gives_a_pre_places_history_a_capital_per_living_people() -> None:
    result, _ = resumed_world([])
    caps = {e.actors[0]: e.region for e in foundings(result.events) if body(e)["kind"] == "capital"}
    assert caps == {"a": 0, "b": 1, "c": 2}  # each in its homeland


def test_a_resume_only_gives_a_capital_to_the_peoples_that_have_no_place_of_their_own() -> None:
    old = [place("a", "old", 0, time=0.0)]
    result, _ = resumed_world(old)
    caps = {e.actors[0] for e in foundings(result.events) if body(e)["kind"] == "capital"}
    assert caps == {"b", "c"}  # a already founded a place; a people the DM added later is seated


def test_a_people_whose_places_all_fell_is_not_given_a_new_capital_by_a_resume() -> None:
    # a founded a city that has since fallen: it holds nothing, but it is not retroactively reseated
    fallen = [place("a", "old", 0, "city", time=0.0), fall("old", 0, "disaster", time=0.0)]
    result, _ = resumed_world(fallen)
    caps = {e.actors[0] for e in foundings(result.events) if body(e)["kind"] == "capital"}
    assert caps == {"b", "c"}


def test_a_resume_seats_nobody_who_holds_a_settlement_from_a_ruined_realm() -> None:
    # b holds a city founded by a (an inherited settlement): it is not given a capital as well
    held = [place("a", "city", 1, "city", time=0.0)]
    result, _ = resumed_world(held)
    caps = {e.actors[0] for e in foundings(result.events) if body(e)["kind"] == "capital"}
    assert caps == {"c"}


def test_a_pinned_capital_stands_in_for_the_engines_own_at_that_moment() -> None:
    ctx = make_ctx(width=30, height=10, target=40, peoples=(make_people("a"), make_people("b")))
    state = WorldState(ctx, 0.0)
    past = [make_event(K.FOUNDING, (pid,), region=i, population=500) for i, pid in enumerate("ab")]
    for e in past:
        state.apply(e)
    mine = replace(place("a", "plc-mine", 0, "capital", name="My Capital", time=0.0), pinned=True)
    engine = _Engine(ctx, random.Random(1), 0.0, 5.0)
    result = engine.resume(state, from_time=0.0, reserved_ids={mine.id}, forced=[mine], past=past)
    capitals = [
        e for e in foundings(result.events) if body(e)["kind"] == "capital" and e.actors == ("a",)
    ]
    assert [e.id for e in capitals] == [mine.id]  # the DM's, and no second one


def test_a_full_region_stops_founding_places() -> None:
    ctx = make_ctx(width=30, height=10, target=40, peoples=(make_people("a"),))
    engine = _Engine(ctx, random.Random(1), 0.0, 5.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=500))
    for n in range(lore.MAX_PLACES_PER_REGION + 5):
        engine._new_place("a", 0, 1.0 + n * 0.01, "city")  # pyright: ignore[reportPrivateUsage]
    assert len(engine.state.places_in(0)) == lore.MAX_PLACES_PER_REGION  # the rest were declined


def test_a_resumed_run_remembers_past_and_pinned_place_ids_and_names() -> None:
    ctx = make_ctx(width=30, height=10, target=40, peoples=(make_people("a"), make_people("b")))
    engine = _Engine(ctx, random.Random(1), 0.0, 1.0)
    past = [place("z", "plc-old", 0, name="Old Town", time=0.0)]
    pinned = replace(place("a", "plc-pin", 1, name="Pinned Town", time=900.0), pinned=True)
    engine.resume(
        WorldState(ctx, 0.0), from_time=0.0, reserved_ids=set(), forced=[pinned], past=past
    )
    assert {"plc-old", "plc-pin"} <= engine.place_ids
    assert {"Old Town", "Pinned Town"} <= engine.place_names


def test_over_many_worlds_the_live_state_equals_a_replay_and_places_stay_consistent() -> None:
    for seed in range(1, 10):
        result = varied_run(seed) if seed % 2 else busy_run(seed=seed)
        replayed = WorldState(result.state.ctx, 0.0)
        founded_at: dict[str, tuple[int, float]] = {}
        for e in result.events:
            replayed.apply(e)
            if e.kind == K.PLACE and e.payload["action"] == "found":
                founded_at[str(body(e)["id"])] = (int(e.region or 0), e.time)
            if e.kind == K.PLACE and e.payload["action"] == "fall":
                region, when = founded_at[str(e.payload["place_id"])]  # a fall follows a founding
                assert e.region == region
                assert e.time >= when
        assert replayed.snapshot() == result.state.snapshot()
        per_region: dict[int, int] = {}
        for p in result.state.places.values():
            per_region[p.region] = per_region.get(p.region, 0) + 1
        assert max(per_region.values()) <= lore.MAX_PLACES_PER_REGION


# ---- a lost capital is replaced ---------------------------------------------------------------


def seat_world() -> tuple[_Engine, dict[str, int]]:
    from test_land_value import engine_with, strip_world

    ctx, region = strip_world(0.0)
    engine = engine_with(ctx)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=100))
    engine.state.apply(make_event(K.EXPANSION, ("a",), region=region["FOREST"], population=10))
    engine._new_place("a", region["PLAINS"], 1.0, "capital")  # pyright: ignore[reportPrivateUsage]
    return engine, region


def test_a_people_whose_capital_falls_raises_a_new_one_in_land_it_holds() -> None:
    engine, region = seat_world()
    capital = next(p for p in engine.state.places.values() if p.kind == "capital")
    engine._reseat("a", 2.0)  # pyright: ignore[reportPrivateUsage]
    assert len(engine.state.places) == 1, "the seat is still theirs, so nothing moves"
    engine._fall(capital, 3.0, "war")  # pyright: ignore[reportPrivateUsage]
    engine._reseat("a", 3.0)  # pyright: ignore[reportPrivateUsage]
    moved = [e for e in engine.events if e.payload.get("reason") == "relocation"]
    assert len(moved) == 1
    assert moved[0].region == region["FOREST"]
    assert moved[0].payload["replaces"] == capital.id
    assert "new capital" in moved[0].text
    engine._reseat("a", 4.0)  # pyright: ignore[reportPrivateUsage]
    assert len([e for e in engine.events if e.payload.get("reason") == "relocation"]) == 1


def test_a_people_that_never_had_a_capital_is_not_given_one_by_losing_it() -> None:
    from test_land_value import engine_with, strip_world

    ctx, region = strip_world(0.0)
    engine = engine_with(ctx)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=100))
    engine._reseat("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    assert not engine.state.places


def test_relocations_turn_up_in_busy_worlds_with_a_replaced_capital_named() -> None:
    moves: list[Event] = []
    for seed in range(1, 9):  # (replay equality is checked for every world by the test below)
        moves += [
            e
            for e in busy_run(seed).events
            if e.kind == K.PLACE and e.payload.get("reason") == "relocation"
        ]
    assert moves, "some capital is lost and replaced across eight busy worlds"
    for e in moves:
        assert e.region is not None
        assert isinstance(e.payload.get("replaces"), str)


# ---- places and capacity ----------------------------------------------------------------------


def with_effect(effect: float) -> WorldState:
    ctx = make_ctx(
        width=30,
        height=10,
        target=30,
        peoples=tuple(make_people(p) for p in "ab"),
        params=SimParams(place_effect=effect),
    )
    state = WorldState(ctx, 0.0)
    state.apply(make_event(K.FOUNDING, ("a",), region=0, population=100))
    return state


def test_a_standing_place_raises_its_regions_capacity_and_a_ruin_does_not() -> None:
    state = with_effect(0.5)
    base = state.ctx.capacity[0]
    assert state.capacity_of("a") == pytest.approx(base)
    state.apply(place("a", "cap", 0, "capital", time=1.0))
    assert state.capacity_of("a") == pytest.approx(base * 1.5)
    state.apply(place("a", "town", 0, "city", time=1.5))  # (the best place counts, not the sum)
    assert state.capacity_of("a") == pytest.approx(base * 1.5)
    state.apply(fall("cap", 0, time=2.0))
    assert state.capacity_of("a") == pytest.approx(base * 1.25)  # the city is still standing
    state.apply(fall("town", 0, time=3.0))
    assert state.capacity_of("a") == pytest.approx(base)


def test_the_bonus_goes_to_whoever_holds_the_region() -> None:
    state = with_effect(1.0)
    state.apply(place("a", "cap", 0, "capital", time=1.0))
    before_b = state.capacity_of("b") if "b" in state.peoples else 0.0
    assert before_b == 0.0
    state.apply(make_event(K.FOUNDING, ("b",), time=2.0, region=1, population=100))
    assert state.capacity_of("b") == pytest.approx(state.ctx.capacity[1])


def test_growth_before_a_place_appears_uses_the_old_capacity() -> None:
    boosted = with_effect(1.0)
    plain = with_effect(0.0)
    for state in (boosted, plain):
        state.apply(place("a", "cap", 0, "capital", time=50.0))
    later = 100.0
    assert plain.population_at("a", later) == pytest.approx(plain.population_at("a", later))
    # a boost only ever helps from the moment the place stands
    assert boosted.population_at("a", 50.0) == pytest.approx(plain.population_at("a", 50.0))
    assert boosted.population_at("a", later) >= plain.population_at("a", later)


def test_with_the_effect_off_places_change_no_number_at_all() -> None:
    state = with_effect(0.0)
    population = state.population_at("a", 40.0)
    state.apply(place("a", "cap", 0, "capital", time=10.0))
    assert state.peoples["a"].as_of == 0.0, "nothing is committed early when the effect is off"
    assert state.population_at("a", 40.0) == population


def test_place_boost_survives_a_copy() -> None:
    state = with_effect(0.5)
    state.apply(place("a", "cap", 0, "capital", time=1.0))
    clone = state.copy()
    assert clone.capacity_of("a") == state.capacity_of("a")
    clone.apply(fall("cap", 0, time=2.0))
    assert clone.capacity_of("a") < state.capacity_of("a")
