import functools
import os
import sys
from pathlib import Path

import pytest

SAMPLES_DIR = Path(__file__).resolve().parents[3] / "samples"
GOLDEN_DIR = Path(__file__).resolve().parent / "golden"

# How many workers `-n auto` gets next to other test runs.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))
from pytest_share import pytest_configure, pytest_xdist_auto_num_workers  # noqa: E402, F401


# Under pytest-xdist every core already runs a worker. Left alone, each
# worker's SaT model (onnxruntime) and tesseract (OpenMP) also start a
# thread per core that spin-waits, and they starve each other: OCR tests
# that take 0.7s alone took 40s, and the textpipe suite burned ~13 min of
# CPU. Tesseract gets one thread. ONNX gets a few, with spinning off (what
# TEXTPIPE_ONNX_THREADS does), because one long sample run (book.pdf)
# sets the suite's wall time and finishes ~40% sooner on 4 threads than on 1.
if os.environ.get("PYTEST_XDIST_WORKER"):
    os.environ.setdefault("TEXTPIPE_ONNX_THREADS", "4")
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")


def pytest_addoption(parser):
    parser.addoption(
        "--update-golden",
        action="store_true",
        default=False,
        help="Regenerate golden/<sample>/{text,chunks}.json instead of comparing against them.",
    )


@pytest.fixture
def update_golden(request):
    return request.config.getoption("--update-golden")


@functools.cache
def run_sample(name: str):
    """`pipeline.run` on samples/<name> with default options, memoized per
    process. A full run of paper.pdf/scanned.pdf (OCR) takes long enough to
    dominate the suite, and several tests only *read* the same result. So
    don't mutate what this returns. Under xdist the cache is per worker: mark
    tests sharing a sample with `sample_group(name)` so `--dist loadgroup`
    keeps them on one worker."""
    from textpipe import pipeline
    from textpipe.types import PipelineOptions

    return pipeline.run(SAMPLES_DIR / name, PipelineOptions())


def sample_group(name: str):
    return pytest.mark.xdist_group(name)
