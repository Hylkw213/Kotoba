"""Voice models: which engines are on, downloaded and how fast (ADR 0038).

Kokoro is always on. Every other engine in the catalog (`optional: true`
in engines.yaml: Kitten TTS, Zonos 3, VoxCPM2) is a voice model the user
turns on in Settings:

- **On** (`settings.enabled_engines_json`): the desktop app runs its
  engine process (it polls `GET /api/engines/processes`), and the api asks
  it to load, which downloads the model the first time (the engine reports
  `downloading` with a percentage). Turning one on is also how a book's
  "Prepare" dialog downloads a model it wants.
- **Downloaded**: every repository in its `weights` is complete in the
  Hugging Face cache (the engine's `common/hf_download.py` marks a
  snapshot complete), or the engine has loaded since this api started.
- **Packages**: on a CPU the desktop app installs what these models need
  besides their weights (PyTorch, ...) when the first one is turned on, and
  tells how far it is (`set_packages`, ADR 43). Until then a model that is
  on is "downloading", with `progress.stage` "installing".
- **Off**: the desktop stops its process; the download stays. "Remove"
  turns it off and deletes the download.

A model this installation can't run (`config.unavailable_reason`: a
`gpu_only` one without a GPU, or one the desktop app can't start on this
platform) has no engine at all; `describe` still lists it, with state
"unavailable" and the reason, so Settings can say why it's missing. Its
languages don't count as supported anywhere.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any

import aiosqlite

from app.config import EngineConfig, get_engine_device, unavailable_engines
from app.services.events import GLOBAL_TOPIC

logger = logging.getLogger(__name__)

# Seconds of audio per word at speed 1.0: the 155 words a minute the
# player's clock and the export dialog assume.
AUDIO_S_PER_WORD = 60 / 155
# How long `ensure_loaded` waits for the desktop to start a process.
START_TIMEOUT_S = 120.0


def hub_dir() -> Path:
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"])
    home = os.environ.get("HF_HOME") or str(Path.home() / ".cache" / "huggingface")
    return Path(home) / "hub"


def _repo_dir(repo: str) -> Path:
    return hub_dir() / f"models--{repo.replace('/', '--')}"


def is_downloaded(cfg: EngineConfig) -> bool:
    if not cfg.weights:
        return False
    for w in cfg.weights:
        snap = _repo_dir(w.repo) / "snapshots" / w.revision
        if not snap.is_dir() or not any(snap.glob(".kotoba-complete-*")):
            return False
    return True


def download_size_bytes(cfg: EngineConfig) -> int:
    total = 0
    for w in cfg.weights:
        blobs = _repo_dir(w.repo) / "blobs"
        if blobs.is_dir():
            total += sum(f.stat().st_size for f in blobs.iterdir() if f.is_file())
    return total


def remove_repo(repo: str) -> None:
    """Deletes a model's download, including its files in huggingface_hub's
    shared blob store (huggingface_hub >= 2.6 keeps each file once, in
    `<hub>/blobs/<xx>/<hash>`, and the model's own `blobs/` only links
    there: deleting the model's folder alone frees almost nothing). A shared
    file goes only once no other model's folder links to it."""
    repo_dir = _repo_dir(repo)
    hub = hub_dir().resolve()
    shared = hub / "blobs"
    targets: set[Path] = set()
    blobs = repo_dir / "blobs"
    if blobs.is_dir():
        for f in blobs.iterdir():
            if f.is_symlink():
                t = f.resolve()
                if t.parent.parent == shared:
                    targets.add(t)
    shutil.rmtree(repo_dir, ignore_errors=True)
    if not targets:
        return
    still_used: set[Path] = set()
    for other in hub.glob("models--*/blobs/*"):
        if other.is_symlink():
            still_used.add(other.resolve())
    for t in targets - still_used:
        for f in (t, t.with_name(t.name + ".refs"), t.with_name(t.name + ".lock")):
            try:
                f.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                logger.warning("couldn't delete %s", f, exc_info=True)


async def enabled_ids(db: aiosqlite.Connection) -> list[str]:
    cur = await db.execute("SELECT enabled_engines_json FROM settings WHERE id = 1")
    row = await cur.fetchone()
    try:
        data = json.loads(row["enabled_engines_json"] if row else "[]")
    except (ValueError, TypeError):
        data = []
    return [e for e in data if isinstance(e, str)] if isinstance(data, list) else []


async def _write_enabled(db: aiosqlite.Connection, ids: list[str]) -> None:
    await db.execute("UPDATE settings SET enabled_engines_json = ? WHERE id = 1", (json.dumps(sorted(set(ids))),))
    await db.commit()


class VoiceModels:
    def __init__(self, engines, db: aiosqlite.Connection, bus, unavailable=None) -> None:
        self.engines = engines
        # (config, reason) of the catalog's models that can't run here.
        self.unavailable: list[tuple[EngineConfig, str]] = (
            list(unavailable) if unavailable is not None else unavailable_engines()
        )
        self.db = db
        self.bus = bus
        # Loaded since this api started (so downloaded, whatever the cache
        # folder says, e.g. a model the engine found elsewhere).
        self._loaded_once: set[str] = set()
        self._tasks: dict[str, asyncio.Task] = {}
        # Turning models on/off reads, changes and writes one list: two quick
        # clicks must not both read the old list (the second would undo the
        # first).
        self._enable_lock = asyncio.Lock()
        # The models' packages (`set_packages`): MB still to download, percent
        # while installing, and why it failed.
        self._packages_mb = 0
        self._packages_pct: float | None = None
        self._packages_error: str | None = None

    # -- state -------------------------------------------------------------

    async def running_ids(self) -> list[str]:
        """The engine processes this installation should run now."""
        enabled = set(await enabled_ids(self.db))
        return [
            cfg.id for cfg in self.engines.configs.values() if not cfg.optional or cfg.id in enabled
        ]

    def speed_x(self, cfg: EngineConfig) -> tuple[float | None, bool]:
        """(times faster than real time here, measured?)."""
        device = get_engine_device()
        speed = getattr(self.engines, "speed", None)
        if speed is not None:
            measured = speed.measured(f"{cfg.id}:{device}")
            if measured is not None:
                return measured, True
        return cfg.speed.get(device), False

    async def describe(self) -> list[dict[str, Any]]:
        enabled = set(await enabled_ids(self.db))
        catalog = {e["id"]: e for e in await self.engines.catalog()}
        device = get_engine_device()
        out = []
        for cfg in self.engines.configs.values():
            status = catalog.get(cfg.id, {})
            if status.get("warm"):
                self._loaded_once.add(cfg.id)
            on = not cfg.optional or cfg.id in enabled
            # Kokoro (not optional) comes with the app: its weights download
            # on first play and its folder has no completion marker.
            downloaded = not cfg.optional or cfg.id in self._loaded_once or is_downloaded(cfg)
            progress = status.get("progress") or None
            availability = status.get("availability")
            # Kokoro needs none of the packages.
            packages_mb = self._packages_mb if cfg.optional else 0
            error = status.get("error")
            if packages_mb and on:
                error = self._packages_error
                progress = None
                if self._packages_pct is not None:
                    progress = {"stage": "installing", "pct": self._packages_pct}
            if not on:
                state = "off"
            elif packages_mb:
                state = "error" if error else "downloading" if progress else "starting"
            elif progress and progress.get("stage") == "downloading":
                state = "downloading"
            elif availability == "error":
                state = "error"
            elif availability in ("ready", "idle") and downloaded:
                state = "ready"
            elif availability == "unreachable":
                state = "starting"
            else:
                state = "loading"
            speed, measured = self.speed_x(cfg)
            out.append(
                {
                    "id": cfg.id,
                    "display_name": cfg.display_name,
                    "description": cfg.description,
                    "license": cfg.license,
                    "optional": cfg.optional,
                    "gpu_only": cfg.gpu_only,
                    "enabled": on,
                    "downloaded": downloaded,
                    "state": state,
                    "progress": progress,
                    "error": error if state == "error" else None,
                    "download_mb": (cfg.download_mb.get(device) or 0) + packages_mb or None,
                    "on_disk_mb": round(download_size_bytes(cfg) / 1e6) if downloaded else 0,
                    "device": device,
                    "speed_x": speed,
                    "speed_measured": measured,
                    "languages": cfg.languages or status.get("languages") or [],
                    "timing_source": status.get("timing_source"),
                    "unavailable": None,
                }
            )
        for cfg, reason in self.unavailable:
            out.append(
                {
                    "id": cfg.id,
                    "display_name": cfg.display_name,
                    "description": cfg.description,
                    "license": cfg.license,
                    "optional": cfg.optional,
                    "gpu_only": cfg.gpu_only,
                    "enabled": False,
                    "downloaded": False,
                    "state": "unavailable",
                    "progress": None,
                    "error": None,
                    "download_mb": None,
                    "on_disk_mb": 0,
                    "device": device,
                    "speed_x": None,
                    "speed_measured": False,
                    "languages": cfg.languages,
                    "timing_source": None,
                    "unavailable": reason,
                }
            )
        return out

    async def publish(self) -> None:
        await self.bus.publish(GLOBAL_TOPIC, "models.changed", {"models": await self.describe()})

    # -- actions -----------------------------------------------------------

    async def set_packages(self, download_mb: int, pct: float | None, error: str | None) -> None:
        installed = self._packages_mb > 0 and download_mb == 0
        self._packages_mb, self._packages_pct, self._packages_error = download_mb, pct, error
        if installed:
            # The engines start now; loading one may have given up waiting.
            self.resume(await enabled_ids(self.db))
        await self.publish()

    async def set_enabled(self, engine_id: str, on: bool) -> None:
        cfg = self.engines.configs[engine_id]
        if not cfg.optional:
            if not on:
                raise ValueError(f"{cfg.display_name} can't be turned off")
            return
        async with self._enable_lock:
            ids = set(await enabled_ids(self.db))
            if on:
                ids.add(engine_id)
            else:
                ids.discard(engine_id)
                task = self._tasks.pop(engine_id, None)
                if task is not None:
                    task.cancel()
            await _write_enabled(self.db, list(ids))
        if on:
            self._packages_error = None  # "Try again"
            self._start_loading(engine_id)
        await self.publish()

    async def remove_download(self, engine_id: str) -> None:
        cfg = self.engines.configs[engine_id]
        if not cfg.optional:
            raise ValueError(f"{cfg.display_name} can't be removed")
        await self.set_enabled(engine_id, False)
        self._loaded_once.discard(engine_id)
        for w in cfg.weights:
            await asyncio.to_thread(remove_repo, w.repo)
        await self.publish()

    def resume(self, enabled: list[str]) -> None:
        """At startup: an enabled model that isn't downloaded yet (the app
        closed mid-download) carries on downloading."""
        for engine_id in enabled:
            cfg = self.engines.configs.get(engine_id)
            if cfg is not None and cfg.optional and not is_downloaded(cfg):
                self._start_loading(engine_id)

    def _start_loading(self, engine_id: str) -> None:
        if engine_id in self._tasks and not self._tasks[engine_id].done():
            return
        self._tasks[engine_id] = asyncio.create_task(self._load_when_started(engine_id))

    async def _load_when_started(self, engine_id: str) -> None:
        """Waits for the desktop to start the engine, then loads it: the
        first load downloads the model. Progress reaches the UI through the
        engine's status (`engine.status` / `models.changed`).

        Keeps trying while the engine can't be reached (the desktop starts
        it a few seconds after the model is turned on, and restarts it if
        it was just turned off and on again) or is still downloading;
        gives up when the engine reports a load error, or stays unreachable
        for `START_TIMEOUT_S`."""
        loop = asyncio.get_running_loop()
        watcher = asyncio.create_task(self._publish_while_loading(engine_id))
        unreachable_since: float | None = None
        other_failures = 0
        try:
            while True:
                status = await self.engines.fresh_status(engine_id)
                avail = status.get("availability")
                if avail in (None, "unreachable"):
                    if self._packages_pct is not None:
                        unreachable_since = None  # it starts after the install
                        await asyncio.sleep(1.0)
                        continue
                    unreachable_since = unreachable_since or loop.time()
                    if loop.time() - unreachable_since > START_TIMEOUT_S:
                        logger.warning("engine %s didn't start within %.0fs", engine_id, START_TIMEOUT_S)
                        return
                    await asyncio.sleep(1.0)
                    continue
                unreachable_since = None
                try:
                    await self.engines.acquire(engine_id)
                    self._loaded_once.add(engine_id)
                    return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    status = await self.engines.fresh_status(engine_id)
                    stage = (status.get("progress") or {}).get("stage")
                    if status.get("availability") == "error":
                        raise
                    if status.get("availability") in (None, "unreachable") or stage == "downloading":
                        # Restarting, or a big download that outlasted
                        # `acquire`'s own wait: carry on waiting.
                        continue
                    other_failures += 1
                    if other_failures >= 5:
                        raise
                    await asyncio.sleep(2.0)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- reported through the engine's status
            logger.warning("loading %s failed", engine_id, exc_info=True)
        finally:
            watcher.cancel()
            await self.publish()

    async def _publish_while_loading(self, engine_id: str) -> None:
        # `acquire` polls the engine's status while it loads; this turns
        # each poll's result into a `models.changed` for Settings.
        while True:
            await asyncio.sleep(1.0)
            await self.publish()
