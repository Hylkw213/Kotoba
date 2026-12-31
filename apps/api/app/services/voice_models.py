"""Voice models: which are downloaded, which engines run, how fast (ADR 0038).

Kokoro is always on. Every other engine in the catalog (`optional: true`
in engines.yaml: Kitten TTS, Zonos 3, VoxCPM2) is a voice model the user
downloads in Settings. There is no on/off: a downloaded model can be used,
and its engine process runs only while something needs it.

- **Download** (`download`): the desktop app starts its engine (it polls
  `GET /api/engines/processes`) and the api asks it to load, which
  downloads the model (the engine reports `downloading` with a
  percentage). Also how a book's "Prepare" dialog downloads a model it
  wants. "Cancel" stops it; what was fetched stays for next time.
- **Downloaded**: every repository in its `weights` is complete in the
  Hugging Face cache (the engine's `common/hf_download.py` marks a
  snapshot complete), or the engine has loaded since this api started.
- **Running only when needed** (`running_ids`): an engine is wanted while
  it downloads, while something waits for it, and for `IDLE_STOP_S` after
  it last loaded or made audio (`EngineManager.note_activity`: preparing a
  book, a sample, live reading). Anything that needs it goes through
  `EngineManager._acquire_instance`, which calls `need` first: that wants
  the engine and waits for its process to answer (the model reads
  "starting" meanwhile), so a request waits instead of failing. Once it
  is no longer wanted the desktop stops the process and the engine is
  `parked`: it reads "idle", with the voices it had when it last ran.
- **Packages**: on a CPU the desktop app installs what these models need
  besides their weights (PyTorch, ...) the first time one is needed, and
  tells how far it is (`set_packages`, ADR 43). Until then a model that is
  wanted is "downloading", with `progress.stage` "installing".
- "Remove" deletes the download (not while the model is in use).

A model this installation can't run (`config.unavailable_reason`: a
`gpu_only` one without a GPU, or one the desktop app can't start on this
platform) has no engine at all; `describe` still lists it, with state
"unavailable" and the reason, so Settings can say why it's missing. Its
languages don't count as supported anywhere.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any


from app.config import EngineConfig, get_engine_device, unavailable_engines
from app.db import Database
from app.services import later_packages
from app.services.events import GLOBAL_TOPIC

logger = logging.getLogger(__name__)

# Seconds of audio per word at speed 1.0: the 155 words a minute the
# player's clock and the export dialog assume.
AUDIO_S_PER_WORD = 60 / 155
# How long a need waits for the desktop to start a process.
START_TIMEOUT_S = 120.0
# How long a voice model's engine keeps running after it was last used, so
# back-to-back work (the next book, another sample) doesn't start and load
# it again. `KOTOBA_ENGINE_IDLE_S` overrides it (tests, trying it out).
IDLE_STOP_S = 600.0
# How long an engine may run at startup to say which voices it has.
LEARN_VOICES_S = 180.0
# Made audio (or loaded) this recently, a model counts as in use: its
# download can't be removed (a book being prepared asks for its next part
# right after the last one).
IN_USE_S = 15.0


def idle_stop_s() -> float:
    try:
        return float(os.environ.get("KOTOBA_ENGINE_IDLE_S", IDLE_STOP_S))
    except ValueError:
        return IDLE_STOP_S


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


def is_available(cfg: EngineConfig) -> bool:
    """Whether a new book may be moved to this model: Kokoro, or a voice
    model that is downloaded (doc_language.choose_voice)."""
    return not cfg.optional or is_downloaded(cfg)


class VoiceModels:
    def __init__(self, engines, db: Database, bus, unavailable=None) -> None:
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
        # Downloads asked for and not finished (`download`).
        self._tasks: dict[str, asyncio.Task] = {}
        # Engines something is waiting for (`need`), one wait each.
        self._starting: dict[str, asyncio.Task] = {}
        # When each optional engine last answered a need (monotonic).
        self._last_used: dict[str, float] = {}
        # Engines run at startup only to learn their voices, until when.
        self._learning: dict[str, float] = {}
        # The models' packages (`set_packages`): MB still to download, percent
        # while installing, and why it failed.
        self._packages_mb = 0
        self._packages_pct: float | None = None
        self._packages_error: str | None = None
        engines.on_demand = self.need
        engines.being_started = self._starting

    async def start(self) -> None:
        """At startup nothing needs a voice model yet: every one is parked
        until something does. Except, briefly, a downloaded one whose voices
        aren't known yet (the first start after an update, or a model
        downloaded by another install): its engine runs until it has said
        which voices it has, so pickers can offer them."""
        deadline = time.monotonic() + LEARN_VOICES_S
        for cfg in self._optional():
            if cfg.id not in getattr(self.engines, "_known", {}) and is_downloaded(cfg):
                self._learning[cfg.id] = deadline
        self._update_parked()
        for cfg in self._optional():
            await self.engines._recompute_merged(cfg)

    # -- state -------------------------------------------------------------

    def _optional(self) -> list[EngineConfig]:
        return [c for c in self.engines.configs.values() if c.optional]

    def _last_activity(self, engine_id: str) -> float:
        """The latest of: a need answered, the engine loading or making
        audio (any of its instances)."""
        acts = getattr(self.engines, "_last_activity", {}) or {}
        times = [t for k, t in acts.items() if k == engine_id or k.startswith(f"{engine_id}#")]
        return max([self._last_used.get(engine_id, float("-inf")), *times])

    def _wanted(self, cfg: EngineConfig) -> bool:
        if not cfg.optional:
            return True
        if cfg.id in self._starting or self._downloading(cfg.id):
            return True
        if cfg.id in self._learning:
            if cfg.id not in self.engines._known and time.monotonic() < self._learning[cfg.id]:
                return True
            del self._learning[cfg.id]
        status = self.engines.get_cached(cfg.id) or {}
        if not status.get("parked") and (status.get("progress") or status.get("availability") == "loading"):
            return True  # loading or downloading: never stopped halfway
        return time.monotonic() - self._last_activity(cfg.id) < idle_stop_s()

    def _downloading(self, engine_id: str) -> bool:
        task = self._tasks.get(engine_id)
        return task is not None and not task.done()

    def _update_parked(self) -> None:
        self.engines.parked = {c.id for c in self._optional() if not self._wanted(c)}

    async def running_ids(self) -> list[str]:
        """The engine processes this installation should run now: Kokoro,
        and each voice model something needs (see the module docstring).
        The desktop app and the worktree hub follow this list."""
        was = set(self.engines.parked)
        self._update_parked()
        for engine_id in self.engines.parked - was:
            logger.info("voice model %s not needed for %.0f s: its engine can stop", engine_id, idle_stop_s())
            await self.engines._recompute_merged(self.engines.configs[engine_id])
        return [cfg.id for cfg in self.engines.configs.values() if cfg.id not in self.engines.parked]

    async def need(self, engine_id: str) -> None:
        """Something needs `engine_id` now (`EngineManager._acquire_instance`
        calls this before loading it): keeps it wanted, and when its process
        isn't running, asks for it and waits until it answers (at most
        `START_TIMEOUT_S`; the caller's own load then reports what went
        wrong)."""
        cfg = self.engines.configs.get(engine_id)
        if cfg is None or not cfg.optional:
            return
        self._last_used[engine_id] = time.monotonic()
        task = self._starting.get(engine_id)
        if task is None and engine_id in self.engines.parked:
            task = asyncio.create_task(self._wait_started(engine_id))
            self._starting[engine_id] = task
        if task is not None:
            await asyncio.shield(task)

    async def _wait_started(self, engine_id: str) -> None:
        loop = asyncio.get_running_loop()
        try:
            self.engines.parked.discard(engine_id)
            logger.info("voice model %s is needed: starting its engine", engine_id)
            await self.publish()
            since = loop.time()
            while True:
                status = await self.engines.fresh_status(engine_id)
                if status.get("availability") not in (None, "unreachable"):
                    return
                if later_packages.pending():
                    since = loop.time()  # no engine starts before they are there (ADR 58)
                # The desktop installs the packages first (ADR 43).
                if self._packages_pct is None and loop.time() - since > START_TIMEOUT_S:
                    logger.warning("engine %s didn't start within %.0fs", engine_id, START_TIMEOUT_S)
                    return
                await asyncio.sleep(1.0)
        finally:
            self._starting.pop(engine_id, None)
            self._last_used[engine_id] = time.monotonic()
            await self.publish()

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
        self._update_parked()
        catalog = {e["id"]: e for e in await self.engines.catalog()}
        device = get_engine_device()
        out = []
        for cfg in self.engines.configs.values():
            status = catalog.get(cfg.id, {})
            if status.get("warm"):
                self._loaded_once.add(cfg.id)
            # Kokoro (not optional) comes with the app: its weights download
            # on first play and its folder has no completion marker.
            downloaded = not cfg.optional or cfg.id in self._loaded_once or is_downloaded(cfg)
            downloading = self._downloading(cfg.id)
            # In use or about to be: its engine runs (or is starting).
            on = cfg.id not in self.engines.parked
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
            if not downloaded and not downloading:
                state = "off"  # not downloaded
            elif not on:
                state = "ready"  # downloaded; its engine starts when needed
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
                    # Downloaded (or downloading): it can be used. Kept
                    # under this name for older clients.
                    "enabled": downloaded or downloading,
                    # Its engine process runs now (or is starting), and
                    # has the model in memory.
                    "running": on,
                    "loaded": bool(on and status.get("warm")),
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
                    "running": False,
                    "loaded": False,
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
            # The engines start now; a download may have given up waiting.
            for engine_id in list(self._tasks):
                if self._tasks[engine_id].done() and not is_downloaded(self.engines.configs[engine_id]):
                    self._start_loading(engine_id)
        await self.publish()

    async def download(self, engine_id: str) -> None:
        """Downloads a voice model: its engine starts and loads it (the
        first load fetches the weights). Kokoro needs nothing."""
        cfg = self.engines.configs[engine_id]
        if not cfg.optional:
            return
        self._packages_error = None  # "Try again"
        self._last_used[engine_id] = time.monotonic()
        self.engines.parked.discard(engine_id)
        self._start_loading(engine_id)
        await self.publish()

    async def cancel_download(self, engine_id: str) -> None:
        """Stops a download (what was fetched stays for next time)."""
        cfg = self.engines.configs[engine_id]
        if not cfg.optional:
            raise ValueError(f"{cfg.display_name} is always on")
        task = self._tasks.pop(engine_id, None)
        if task is not None:
            task.cancel()
        self._last_used.pop(engine_id, None)
        await self.running_ids()
        await self.publish()

    def in_use(self, engine_id: str) -> bool:
        """Its engine is starting, making audio, or did so moments ago (a
        book being prepared asks for the next part right after)."""
        if engine_id in self._starting:
            return True
        inflight = getattr(self.engines, "_inflight_synth", {}) or {}
        if any(n > 0 for k, n in inflight.items() if k == engine_id or k.startswith(f"{engine_id}#")):
            return True
        acts = getattr(self.engines, "_last_activity", {}) or {}
        times = [t for k, t in acts.items() if k == engine_id or k.startswith(f"{engine_id}#")]
        return bool(times) and time.monotonic() - max(times) < IN_USE_S

    async def remove_download(self, engine_id: str) -> None:
        """Deletes the download. Refused while the model is in use (a book
        being prepared with it would fail part-way, and its engine would
        fetch the model again at once): the user tries again when it's
        done."""
        cfg = self.engines.configs[engine_id]
        if not cfg.optional:
            raise ValueError(f"{cfg.display_name} can't be removed")
        if self.in_use(engine_id):
            raise ValueError(f"{cfg.display_name} is in use right now. Remove it once it has finished.")
        task = self._tasks.pop(engine_id, None)
        if task is not None:
            task.cancel()
        self._last_used.pop(engine_id, None)
        for k in [k for k in getattr(self.engines, "_last_activity", {}) if k.split("#")[0] == engine_id]:
            self.engines._last_activity.pop(k, None)  # so it stops now
        self._loaded_once.discard(engine_id)
        await self.running_ids()
        for w in cfg.weights:
            await asyncio.to_thread(remove_repo, w.repo)
        await self.publish()

    def _start_loading(self, engine_id: str) -> None:
        if engine_id in self._tasks and not self._tasks[engine_id].done():
            return
        self._tasks[engine_id] = asyncio.create_task(self._load_when_started(engine_id))

    async def _load_when_started(self, engine_id: str) -> None:
        """Waits for the desktop to start the engine, then loads it: the
        first load downloads the model. Progress reaches the UI through the
        engine's status (`engine.status` / `models.changed`).

        Keeps trying while the engine can't be reached (the desktop starts
        it a few seconds after the download is asked for) or is still
        downloading;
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
                    if self._packages_pct is not None or later_packages.pending():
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
                    self._last_used[engine_id] = time.monotonic()
                    if self.engines.on_voices_known:
                        self.engines.on_voices_known()  # downloaded: books can use it now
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
