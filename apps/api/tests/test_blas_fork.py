"""Starting ffmpeg while numpy is multiplying in a thread hung the api."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("uvloop")

SCRIPT = """
import app  # sets what this is about, before numpy
import asyncio, threading
import numpy as np, uvloop

done = False

def multiply():
    a = np.random.rand(90, 768).astype("f4")
    while not done:
        a @ a[::-1].T

async def main():
    global done
    threading.Thread(target=multiply, daemon=True).start()
    for _ in range(300):
        await (await asyncio.create_subprocess_exec("true")).wait()
    done = True

uvloop.run(main())
"""


def test_a_process_can_be_started_while_numpy_is_busy():
    env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
    subprocess.run([sys.executable, "-c", SCRIPT], cwd=Path(__file__).parents[1], env=env, timeout=30, check=True)
