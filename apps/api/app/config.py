"""App configuration: env vars, and the static engine catalog (engines.yaml)."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel

APP_DIR = Path(__file__).parent
ENGINES_CONFIG_PATH = Path(os.environ.get("ENGINES_CONFIG", str(APP_DIR / "engines.yaml")))


def get_data_dir() -> Path:
    """Resolved on every call (not cached at import time) so tests can set
    `DATA_DIR` per test run and point it at a fresh `tmp_path`."""
    return Path(os.environ.get("DATA_DIR", "/data"))


def get_models_dir() -> Path:
    return Path(os.environ.get("MODELS_DIR", "/models"))


def get_db_path() -> Path:
    return get_data_dir() / "app.sqlite"


def get_docs_dir() -> Path:
    return get_data_dir() / "docs"


class EngineConfig(BaseModel):
    id: str
    display_name: str
    url: str
    coresident: bool = False
    default_voice: str | None = None


def load_engine_configs(path: Path = ENGINES_CONFIG_PATH) -> list[EngineConfig]:
    data = yaml.safe_load(path.read_text())
    return [EngineConfig(**e) for e in data.get("engines", [])]
