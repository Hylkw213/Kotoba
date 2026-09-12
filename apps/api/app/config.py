"""App configuration: env vars, and the static engine catalog (engines.yaml)."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel

APP_DIR = Path(__file__).parent
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
MODELS_DIR = Path(os.environ.get("MODELS_DIR", "/models"))
ENGINES_CONFIG_PATH = Path(os.environ.get("ENGINES_CONFIG", str(APP_DIR / "engines.yaml")))


class EngineConfig(BaseModel):
    id: str
    display_name: str
    url: str
    coresident: bool = False
    default_voice: str | None = None


def load_engine_configs(path: Path = ENGINES_CONFIG_PATH) -> list[EngineConfig]:
    data = yaml.safe_load(path.read_text())
    return [EngineConfig(**e) for e in data.get("engines", [])]
