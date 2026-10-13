"""Runs the front end's pure-helper unit tests (Node's built-in test runner)."""

import shutil
import subprocess
from pathlib import Path

import pytest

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
