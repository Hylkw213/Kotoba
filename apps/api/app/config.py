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


def get_previews_dir() -> Path:
    return get_data_dir() / "previews"


def get_opus_bitrate() -> str:
    return os.environ.get("OPUS_BITRATE", "48k")


def get_scheduler_lookahead() -> int:
    return int(os.environ.get("SCHEDULER_LOOKAHEAD", "6"))


# The host's $HOME, passed through by docker-compose.yml's `api` service
# (`HOST_HOME: ${HOME}`) alongside the matching `${HOME}:${HOME}:rw` bind
# mount -- the container has read-write access to the whole host home
# directory, at the identical path, with zero user configuration (needed
# so app/services/trash.py can actually delete a purged library book's
# source file; see docker-compose.yml's comment on the mount).
# The library-import feature's folder path (`settings.library_folder_path`,
# live/user-editable via Settings) must resolve to somewhere under this
# directory; see `app/services/library_scan.py::resolve_library_path`.
# `None` (not `""`) means the container wasn't started via docker-compose
# (e.g. `uv run` on the host directly) or `$HOME` was somehow unset --
# same "not configured" convention as `get_gpu_sysfs_card`.
def get_host_home_dir() -> str | None:
    return os.environ.get("HOST_HOME") or None


# -- VRAM governor (see app/services/vram.py + EngineManager's governor) ---

# Pins the sysfs card `VramReader` reads (e.g. "card1"); unset auto-detects
# the first `/sys/class/drm/card*` with a `mem_info_vram_total` file.
def get_gpu_sysfs_card() -> str | None:
    return os.environ.get("GPU_SYSFS_CARD") or None


# VRAM (MB) reserved for the desktop compositor / games / anything else on
# the card -- the governor's budget is `total - reserve`. This is only the
# PROCESS DEFAULT: the live, user-editable value lives in the persisted
# `settings.vram_reserve_mb` column (see models.py/schema.sql) and always
# wins once the DB is up; this env var seeds that column's default and is
# also `EngineManager`'s own fallback before the settings row has been
# read (defensive only -- `Scheduler.start()` restores it from the DB the
# same way it restores `gpu_mode`).
def get_gpu_vram_reserve_mb_default() -> int:
    return int(os.environ.get("GPU_VRAM_RESERVE_MB", "4096"))


# Optional hard override for the budget itself (bypasses `total - reserve`
# entirely) -- env-only, not user-editable via Settings, for an operator
# who wants a fixed number regardless of what the card reports as total.
def get_gpu_vram_budget_mb_override() -> int | None:
    v = os.environ.get("GPU_VRAM_BUDGET_MB")
    return int(v) if v else None


# Fallback "expected VRAM once loaded" per engine (MB), used by the
# governor's admission check *before* an engine has ever been loaded (so
# there's no observed `vram_used_mb` yet to go on). Overridable per engine
# via `expected_vram_mb` in engines.yaml; refined at runtime from the last
# observed `vram_used_mb` after a successful `/load` (see EngineManager).
DEFAULT_EXPECTED_VRAM_MB: dict[str, int] = {
    "kokoro": 1000,
    "chatterbox": 3700,
    "qwen3tts": 4700,
    "tada": 3000,
}


class EngineConfig(BaseModel):
    id: str
    display_name: str
    url: str
    coresident: bool = False
    default_voice: str | None = None
    # None means "use DEFAULT_EXPECTED_VRAM_MB.get(id)" -- see
    # `load_engine_configs` below, which fills this in from the table for
    # any engine that doesn't set it explicitly in engines.yaml.
    expected_vram_mb: int | None = None


def load_engine_configs(path: Path = ENGINES_CONFIG_PATH) -> list[EngineConfig]:
    """Loads `engines.yaml`, applying `ENGINE_URL_<ID_UPPER>` env overrides on
    top of the compose-hostname URLs baked into the catalog — lets the API
    run on the host with uvicorn against a live engine container (e.g.
    `ENGINE_URL_KOKORO=http://localhost:8101`) without editing the catalog.
    Resolved on every call (not cached) so tests can set the env per run.
    """
    data = yaml.safe_load(path.read_text())
    configs = [EngineConfig(**e) for e in data.get("engines", [])]
    for cfg in configs:
        override = os.environ.get(f"ENGINE_URL_{cfg.id.upper()}")
        if override:
            cfg.url = override
        if cfg.expected_vram_mb is None:
            cfg.expected_vram_mb = DEFAULT_EXPECTED_VRAM_MB.get(cfg.id)
    return configs
