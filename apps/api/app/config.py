"""App configuration: env vars, and the static engine catalog (engines.yaml)."""

from __future__ import annotations

import functools
import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

APP_DIR = Path(__file__).parent
ENGINES_CONFIG_PATH = Path(os.environ.get("ENGINES_CONFIG", str(APP_DIR / "engines.yaml")))


def get_api_token() -> str | None:
    """Per-launch secret the desktop app passes in (ADR 0029). Unset means
    dev mode: no bearer check (Host/Origin checks still apply)."""
    return os.environ.get("KOTOBA_API_TOKEN") or None


def get_engine_token() -> str | None:
    """Bearer token sent to the engine(s); same env name the engine reads."""
    return os.environ.get("ENGINE_TOKEN") or None


def get_engine_uds() -> str | None:
    """Unix socket path of the (single) engine, set by the desktop app
    (ADR 0030). When set, `EngineManager` talks to every engine URL over
    this socket (the URL's host only becomes the `Host` header); unset
    keeps plain TCP to the `ENGINE_URL_*` / engines.yaml URLs."""
    return os.environ.get("ENGINE_UDS") or None


def allow_newer_schema() -> bool:
    """`KOTOBA_ALLOW_NEWER_SCHEMA=1`: the desktop app sets it only after the
    user forced a downgrade past a library format change (#317, #320). Then
    a library from a newer Kotoba is opened anyway, with a loud warning,
    instead of refused (db.NewerLibraryError)."""
    return os.environ.get("KOTOBA_ALLOW_NEWER_SCHEMA") == "1"


def get_max_upload_bytes() -> int:
    return int(os.environ.get("KOTOBA_MAX_UPLOAD_BYTES", str(1024**3)))


def get_data_dir() -> Path:
    """Resolved on every call (not cached at import time) so tests can set
    `DATA_DIR` per test run and point it at a fresh `tmp_path`."""
    return Path(os.environ.get("DATA_DIR", "/data"))


def get_db_path() -> Path:
    return get_data_dir() / "app.sqlite"


def get_docs_dir() -> Path:
    return get_data_dir() / "docs"


def get_previews_dir() -> Path:
    return get_data_dir() / "previews"


def get_opus_bitrate() -> str:
    return os.environ.get("OPUS_BITRATE", "24k")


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
# the `/sys/class/drm/card*` with the most memory.
def get_gpu_sysfs_card() -> str | None:
    return os.environ.get("GPU_SYSFS_CARD") or None


# VRAM (MB) reserved for the desktop compositor / games / anything else on
# the card -- the governor's budget is `total - reserve`. This is only the
# PROCESS DEFAULT: the live, user-editable value lives in the persisted
# `settings.vram_reserve_mb` column (see models.py/schema.sql) and always
# wins once the DB is up; this env var seeds that column's default and is
# also `EngineManager`'s own fallback before the settings row has been
# read (defensive only -- `Scheduler.start()` restores it from the DB).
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
    "kitten": 1400,
    "zonos": 4300,
    "voxcpm": 7800,
}


class WeightsRef(BaseModel):
    """A Hugging Face repository an engine downloads, at a pinned commit."""

    repo: str
    revision: str


def get_engine_device() -> str:
    """"gpu" or "cpu": what the engines run on here. The desktop app sets
    `KOTOBA_DEVICE` from its runtime flavor; otherwise "cpu" unless
    `ENGINE_DEVICE` says cuda (compose with the GPU overlay)."""
    v = (os.environ.get("KOTOBA_DEVICE") or "").lower()
    if v in ("gpu", "cpu"):
        return v
    return "gpu" if os.environ.get("ENGINE_DEVICE", "").lower() == "cuda" else "cpu"


def get_engines_offered() -> list[str] | None:
    """`KOTOBA_ENGINES` (comma separated, set by the desktop app): the
    engine ids this installation can run. None = every catalog entry."""
    v = os.environ.get("KOTOBA_ENGINES")
    if v is None:
        return None
    return [e.strip() for e in v.split(",") if e.strip()]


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
    # Additional replica URLs for a pool-backed engine (M12: several
    # independent Kokoro containers, each with its own process-local pair
    # of prepare/synth locks -- see `engines/common/server.py` and the
    # module docstring of `app/services/engines.py`'s "Replica pools"
    # section for why one process can't just be told to do more work).
    # `url` above is ALWAYS the pool's replica 0 -- deliberately kept
    # separate from this list, not e.g. `replica_urls[0]`, so every caller
    # that only ever reads `.url` (which is most of this codebase pre-M12)
    # keeps seeing exactly the single URL it always has, with zero
    # awareness that a pool exists. Empty for every engine that isn't
    # replicated (everything except Kokoro today) -- `EngineManager` treats
    # that identically to "a pool of size 1", not as a special case.
    replica_urls: list[str] = Field(default_factory=list)
    # Per-replica unix socket paths (desktop app, ADR 0030 + parallel
    # prepare), index-aligned with `[url, *replica_urls]`; from the
    # `ENGINE_UDS_<ID>` env override. Empty means every replica uses the
    # global `ENGINE_UDS` transport (or plain TCP).
    uds_paths: list[str] = Field(default_factory=list)
    # Voice models (ADR 0038). `optional`: downloaded in Settings, its
    # engine runs only while something needs it (Kokoro always runs). `gpu_only`: never offered without
    # a GPU. `download_mb`/`speed`: per device ("gpu"/"cpu"), for Settings
    # and the time estimate when preparing a book. `weights`: what it
    # downloads, for "is it downloaded" and "remove the download".
    description: str | None = None
    license: str | None = None
    # The languages its voices speak (as the engine's /info says once it
    # runs), so Settings can say it before the model is downloaded.
    languages: list[str] = Field(default_factory=list)
    optional: bool = False
    gpu_only: bool = False
    download_mb: dict[str, int] = Field(default_factory=dict)
    speed: dict[str, float] = Field(default_factory=dict)
    weights: list[WeightsRef] = Field(default_factory=list)
    # CPU cores one engine process keeps busy while it prepares a book: its
    # GPU-feeding thread, plus the aligner's threads for an engine without
    # native word timings. The automatic pool runs at most
    # cpu_count / cpu_per_engine of it (engine_scaler.py). None: no CPU
    # limit (Kokoro: its CPU phase is small, VRAM decides).
    cpu_per_engine: float | None = None
    # RAM (MB) one engine process holds once loaded, per device ("gpu"/
    # "cpu"): the automatic pool's first guess of what one more engine
    # costs in RAM, until a loaded engine reports its own `ram_private_mb`
    # (engine_scaler.py, #247). Unset: DEFAULT_RAM_MB.
    ram_mb: dict[str, int] = Field(default_factory=dict)


# What one engine process holds in RAM when engines.yaml doesn't say
# (`EngineConfig.ram_mb`). Kokoro on ROCm measured 1.5 GB private (2.45 GB
# RSS) for 1 GB of VRAM (#247): the torch + GPU runtime, whatever the model.
DEFAULT_RAM_MB = 1600


# Why a catalog entry can't run on this installation (`unavailable_reason`).
NEEDS_GPU = "needs_gpu"  # `gpu_only` on a computer without a usable GPU
CARD_LATER = "card_later"  # `gpu_only`, and that GPU's files are still being downloaded (ADR 58)
NOT_OFFERED = "not_offered"  # not in the desktop app's KOTOBA_ENGINES (e.g. Windows)


def unavailable_reason(cfg: EngineConfig) -> str | None:
    """Why `cfg` can't run here, or None when it can. The one rule for
    every model: the desktop app's list (what it can start on this
    platform), then the device (`gpu_only`). ADR 0038."""
    offered = get_engines_offered()
    if offered is not None and cfg.id not in offered:
        return NOT_OFFERED
    if cfg.gpu_only and get_engine_device() == "cpu":
        return CARD_LATER if os.environ.get("KOTOBA_CARD_LATER") == "1" else NEEDS_GPU
    return None


def card_later_engines() -> dict[str, EngineConfig]:
    """By id: voice models that need the graphics card, on a start that does without it
    only because its files are still being downloaded (ADR 58). They can't run
    now, but what is unfinished in them waits, and what is made can be played."""
    if os.environ.get("KOTOBA_CARD_LATER") != "1":
        return {}
    return _gpu_only(ENGINES_CONFIG_PATH)


@functools.lru_cache(maxsize=1)
def _gpu_only(path: Path) -> dict[str, EngineConfig]:
    return {cfg.id: cfg for cfg in _catalog(path) if cfg.gpu_only}


def unknown_engine(engine_id: str) -> str:
    """What to say about one that isn't there."""
    if later := card_later_engines().get(engine_id):
        return (
            f"{later.display_name} needs your graphics card, which isn't ready to use yet. "
            "Pick another voice, or try again once Kotoba has restarted with it."
        )
    return f"unknown engine {engine_id!r}"


def _catalog(path: Path) -> list[EngineConfig]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [EngineConfig(**e) for e in data.get("engines", [])]


def unavailable_engines(path: Path = ENGINES_CONFIG_PATH) -> list[tuple[EngineConfig, str]]:
    """The catalog's voice models this installation can't run, with the
    reason: Settings lists them as unavailable, and nothing else counts
    them (no engine, no voices, their languages aren't supported)."""
    out = []
    for cfg in _catalog(path):
        reason = unavailable_reason(cfg)
        if reason is not None and cfg.optional:
            out.append((cfg, reason))
    return out


def load_engine_configs(path: Path = ENGINES_CONFIG_PATH) -> list[EngineConfig]:
    """Loads `engines.yaml`, applying env overrides on top of the
    compose-hostname URLs baked into the catalog — lets the API run on the
    host with uvicorn against live engine container(s) without editing the
    catalog. Resolved on every call (not cached) so tests can set the env
    per run. Two overrides, checked per engine id (`cfg.id.upper()`):

    - `ENGINE_URL_<ID>` (e.g. `ENGINE_URL_KOKORO=http://localhost:8101`):
      replaces just `cfg.url` (replica 0) -- unchanged from before pools
      existed, and all a non-replicated engine ever needs. For a
      pool-backed engine this points "the" single-instance API (`acquire`/
      `synthesize` called with a bare engine id -- see `EngineManager`) at
      a different replica 0 while leaving `replica_urls` (from the YAML)
      alone; `just contract`'s default (hits :8101, no env override at
      all) exercises exactly this replica-0-only path.
    - `ENGINE_URLS_<ID>` (e.g.
      `ENGINE_URLS_KOKORO=http://localhost:8101,http://localhost:8105`):
      replaces the WHOLE pool -- first URL becomes `cfg.url`, the rest
      become `cfg.replica_urls`, discarding whatever the YAML had. Wins
      over `ENGINE_URL_<ID>` if both are set (checked first, below), since
      it's the more specific request ("here is the entire pool") rather
      than the narrower ("just move replica 0"). Comma-separated, blank
      entries ignored, matching this file's existing one-var-per-value env
      convention rather than inventing a nested/JSON shape for one field.
    - `ENGINE_UDS_<ID>` (e.g. `ENGINE_UDS_KOKORO=/run/k/engine.sock,
      /run/k/engine-2.sock`): one unix socket per pool member, in order
      (desktop app's parallel prepare). Sizes the pool to the list (every
      member reuses `cfg.url`, whose host is only the `Host` header) and
      gives each `EngineInstance` its own transport; replaces any
      replica URLs. Unset keeps the single global `ENGINE_UDS` behavior.
    """
    # Only what this installation can run (`unavailable_reason`).
    configs = [c for c in _catalog(path) if unavailable_reason(c) is None]
    for cfg in configs:
        uds_override = os.environ.get(f"ENGINE_UDS_{cfg.id.upper()}")
        urls_override = os.environ.get(f"ENGINE_URLS_{cfg.id.upper()}")
        if urls_override:
            urls = [u.strip() for u in urls_override.split(",") if u.strip()]
            if urls:
                cfg.url = urls[0]
                cfg.replica_urls = urls[1:]
        else:
            override = os.environ.get(f"ENGINE_URL_{cfg.id.upper()}")
            if override:
                cfg.url = override
        if uds_override:
            paths = [p.strip() for p in uds_override.split(",") if p.strip()]
            if paths:
                # One pool member per socket. The URL (just a Host header
                # over a socket) is shared, so size the pool to the list.
                cfg.uds_paths = paths
                cfg.replica_urls = [cfg.url] * (len(paths) - 1)
        if cfg.expected_vram_mb is None:
            cfg.expected_vram_mb = DEFAULT_EXPECTED_VRAM_MB.get(cfg.id)
    return configs
