"""Test runs next to each other share the memory (tests/pytest_share.py)."""

from __future__ import annotations

import subprocess
import sys

import pytest

pytest.importorskip("fcntl")
import pytest_share

GB = 10**9


@pytest.mark.parametrize("free, others, workers", [
    (16, 0, 4),  # alone: every core
    (15, 4, 2),  # the other run has only just started
    (4, 1, 1),
    (3, 0, 0),
    (16, 7, 0),
])
def test_fitting(free, others, workers):
    assert pytest_share.fitting(4, 16 * GB, free * GB, others) == workers


def test_a_run_counts_until_it_ends(tmp_path, monkeypatch):
    monkeypatch.setattr(pytest_share, "_claim", None)
    monkeypatch.setattr(pytest_share, "_memory", lambda: (16 * GB, 16 * GB))
    code = f"import pytest_share, pathlib; pytest_share.claim(4, pathlib.Path({str(tmp_path)!r})); print('ok', flush=True); input()"
    other = subprocess.Popen(
        [sys.executable, "-c", code], cwd=pytest_share.__file__.rsplit("/", 1)[0],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert other.stdout.readline() == "ok\n"
        assert pytest_share.claim(None, tmp_path, cores=4) == 2
        pytest_share._claim.close()
    finally:
        other.kill()
        other.wait()
    assert pytest_share.claim(None, tmp_path, cores=4) == 4
    pytest_share._claim.close()
