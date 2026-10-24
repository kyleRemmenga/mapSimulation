"""Runs the front end's pure-helper unit tests (Node's built-in test runner)."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from cartulary.model import EventKind

NODE = shutil.which("node")
TESTS = sorted(Path(__file__).parent.glob("web/*.test.mjs"))


@pytest.mark.skipif(NODE is None, reason="node is not installed, so the UI helpers go untested")
def test_front_end_helpers_pass_their_own_tests() -> None:
    assert NODE is not None
    assert TESTS, "expected tests under tests/web"
    result = subprocess.run(  # noqa: S603
        [NODE, "--test", *map(str, TESTS)], capture_output=True, text=True, check=False, timeout=120
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_every_event_kind_belongs_to_a_history_filter_category() -> None:
    """The History panel filters by category; a kind in none would be unreachable by filter."""
    lib = (Path(__file__).parents[1] / "src/cartulary/web/lib.js").read_text()
    block = lib[lib.index("EVENT_CATEGORIES") :]
    block = block[: block.index("];")]
    listed = set(re.findall(r'"([a-z_]+)"', " ".join(re.findall(r"kinds: \[(.*?)\]", block))))
    assert listed == {kind.value for kind in EventKind}


def test_ui_trait_keys_match_the_model() -> None:
    """The sliders in lib.js must cover exactly the axes the server knows."""
    from cartulary.model import TRAIT_FIELDS

    lib = (Path(__file__).parents[1] / "src/cartulary/web/lib.js").read_text()
    block = lib[lib.index("TRAIT_GROUPS") :]
    block = block[: block.index("export const TRAIT_KEYS")]
    assert sorted(re.findall(r'key: "(\w+)"', block)) == sorted(TRAIT_FIELDS)


def test_the_place_key_and_marker_drawing_cover_every_kind_of_place() -> None:
    """The map key lists PLACE_LABELS and the markers are drawn per kind: none may be missing."""
    from cartulary.lore import PLACE_KINDS

    web = Path(__file__).parents[1] / "src/cartulary/web"
    lib = (web / "lib.js").read_text()
    block = lib[lib.index("export const PLACE_LABELS") :]
    block = block[: block.index("};")]
    assert re.findall(r"(\w+):", block) == list(PLACE_KINDS)  # the key lists them all, in order
    drawing = lib[
        lib.index("export function drawPlaceMark") : lib.index("export const SIDE_MIN_REM")
    ]
    for page in ("main.js", "planet.js"):  # (both pages draw them with the one shared function)
        assert "drawPlaceMark" in (web / page).read_text()
    for kind in PLACE_KINDS:
        if kind != "city":  # (a city is the default square)
            assert f'"{kind}"' in drawing, f"{kind} has no marker shape"
    assert 'id="place-key"' in (web / "index.html").read_text()
