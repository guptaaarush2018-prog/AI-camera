"""Run every tests/check_*.py under pytest.

The checks are plain scripts of asserts that run at import time, so pytest cannot
collect them directly. Each one runs in its own interpreter, the same way it runs by
hand, and a failing assert shows up as that script's output.
"""
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
CHECKS = sorted(TESTS.glob("check_*.py"))


@pytest.mark.parametrize("script", CHECKS, ids=[p.stem for p in CHECKS])
def test_check(script: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-u", str(script)],
        cwd=TESTS.parent,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, (
        f"{script.name} exited {result.returncode}\n"
        f"--- stdout ---\n{result.stdout[-4000:]}\n"
        f"--- stderr ---\n{result.stderr[-4000:]}"
    )
