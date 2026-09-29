import functools
from pathlib import Path

import pytest

SAMPLES_DIR = Path(__file__).resolve().parents[3] / "samples"
GOLDEN_DIR = Path(__file__).resolve().parent / "golden"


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
