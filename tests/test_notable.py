"""The Notable view: key figures and vassal ties, folded from events (``views.notable_payload``)."""

from typing import Any

from cartulary.api.views import notable_payload
from cartulary.model import EventKind, People
from sim_helpers import make_event, make_event_with
from test_sim_vassals import release, submit, world

K = EventKind


class _World:
    """The one thing ``notable_payload`` asks of a world: its peoples."""

    def __init__(self, peoples: tuple[People, ...]) -> None:
        self._peoples = peoples

    def all_peoples(self) -> tuple[People, ...]:
        return self._peoples


def figure(pid: str, name: str, gift: str | None, time: float, *, ident: str) -> Any:
    body: dict[str, Any] = {"id": ident, "name": name}
    if gift:
        body.update(gift=gift, renown=0.8)
    return make_event_with(K.SUCCESSION, (pid,), time, {"figure": body, "reason": "heir"})


def view(events: tuple[Any, ...], count: int = 3) -> dict[str, Any]:
    state = world(count)
    for event in events:
        state.apply(event)
    peoples = tuple(state.ctx.peoples.values())
    return notable_payload(_World(peoples), events, state, 50.0)  # type: ignore[arg-type]  # (a stub with the one method it reads)


def test_only_gifted_rulers_are_listed_reigning_first() -> None:
    payload = view(
        (
            figure("a", "Doric", "conqueror", 5.0, ident="f1"),
            figure("a", "Plain", None, 10.0, ident="f2"),  # (an ordinary ruler)
            figure("b", "Ysolde", "prophet", 12.0, ident="f3"),
            figure("b", "Eadric", "builder", 20.0, ident="f4"),
        )
    )
    names = [f["name"] for f in payload["figures"]]
    # the reigning one first, then past figures newest first (Ysolde ended when Eadric came, Doric
    # when the ordinary ruler did)
    assert names == ["Eadric", "Ysolde", "Doric"]
    assert payload["figures"][0]["end"] is None
    assert payload["figures"][0]["gift"] == "builder"
    assert payload["figures"][0]["people"] == "b"
    assert payload["figures"][1]["end"] == 20.0
    assert payload["figures"][2]["end"] == 10.0


def test_no_figures_and_no_vassals_give_empty_lists() -> None:
    payload = view(())
    assert payload["figures"] == []
    assert payload["vassalage"] == {"ties": [], "spells": []}
    assert payload["time"] == 50.0


def test_a_standing_vassalage_is_a_tie_and_an_open_spell() -> None:
    payload = view((submit("a", "b", 3.0),))
    assert payload["vassalage"]["ties"] == [{"vassal": "b", "suzerain": "a", "since": 3.0}]
    (spell,) = payload["vassalage"]["spells"]
    assert (spell["suzerain"], spell["vassal"], spell["start"], spell["end"]) == (
        "a",
        "b",
        3.0,
        None,
    )


def test_a_release_closes_the_spell_with_its_reason() -> None:
    freed = make_event(K.VASSAL, ("a", "b"), time=9.0, action="release", reason="revolt")
    payload = view((submit("a", "b", 3.0), freed))
    assert payload["vassalage"]["ties"] == []
    (spell,) = payload["vassalage"]["spells"]
    assert (spell["start"], spell["end"], spell["ended"]) == (3.0, 9.0, "revolt")


def test_the_death_of_a_side_ends_the_spell_without_an_event() -> None:
    payload = view((submit("a", "b", 3.0), make_event(K.EXTINCTION, ("a",), time=6.0)))
    assert payload["vassalage"]["ties"] == []
    (spell,) = payload["vassalage"]["spells"]
    assert (spell["end"], spell["ended"]) == (6.0, "extinction")


def test_a_second_submission_after_a_release_is_a_second_spell() -> None:
    payload = view((submit("a", "b", 1.0), release("a", "b", 2.0), submit("a", "b", 4.0)))
    spells = payload["vassalage"]["spells"]
    assert [(s["start"], s["end"]) for s in spells] == [(1.0, 2.0), (4.0, None)]


def test_a_spell_and_a_figure_end_at_the_extinction_not_the_last_update() -> None:
    """The people's state may have been brought up to date long before it died."""
    events = (
        figure("a", "Doric", "conqueror", 2.0, ident="f1"),
        submit("a", "b", 3.0),
        make_event(K.EXTINCTION, ("a",), time=9.0),
    )
    payload = view(events)
    (spell,) = payload["vassalage"]["spells"]
    assert (spell["end"], spell["ended"]) == (9.0, "extinction")
    (doric,) = payload["figures"]
    assert doric["end"] == 9.0


def test_a_vassalage_without_a_recorded_reason_still_reads_as_ended() -> None:
    payload = view((submit("a", "b", 1.0), release("a", "b", 2.0)))  # (no reason recorded)
    (spell,) = payload["vassalage"]["spells"]
    assert (spell["end"], spell["ended"]) == (2.0, None)
