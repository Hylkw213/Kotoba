"""pytest_addoption must live in a conftest.py (loaded before collection)."""

from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--engine-url",
        action="store",
        default="http://localhost:8101",
        help="Base URL of the running engine to contract-test.",
    )


@pytest.fixture(scope="session")
def engine_url(request: pytest.FixtureRequest) -> str:
    return request.config.getoption("--engine-url").rstrip("/")
