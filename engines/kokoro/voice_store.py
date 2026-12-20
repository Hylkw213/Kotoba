"""Local storage for Kokoro voice packs and user-made blends.

Every preset in `voices.json` is part of Kokoro: they are always listed as
installed and can't be deleted (a pack is ~0.5 MB; all of them together are
a fraction of the model). Their packs, `<voices_dir>/<id>.pt`, are fetched in
the background once the model has loaded (`fetch_missing`), and one that is
needed before that is downloaded on the spot (`pack`). Blends are named, immutable weighted
sums of 2-4 preset packs, stored in `<voices_dir>/blends.json` (`common/blends.py`); their packs
are computed on demand (`sum(w_i * pack_i)`), never written to disk.

This module deliberately imports neither torch nor huggingface_hub: the
downloader, HF-cache lookup and tensor loader are injected (see
`Backend._make_store` in engine.py for the real ones), so it is unit
testable with plain Python objects as "tensors" (anything supporting
`float * t` and `t + t`).
"""

from __future__ import annotations

import logging
import os
import secrets
import shutil
import threading
from pathlib import Path
from typing import Any, Callable

from common.backend import VoiceManagementError
from common.blends import BlendStore, is_try
from common.schemas import BlendComponent, Voice

logger = logging.getLogger("engine.kokoro.voices")

DEFAULT_VOICE = "af_heart"
APPROX_PACK_BYTES = 522_000  # each pack is ~0.5 MB
MIGRATED_MARKER = ".migrated"

# downloader(voice_id) -> local path of the downloaded pack (may be in a cache)
Downloader = Callable[[str], Path]
# cache_lookup(voice_id) -> path of a pack already in the HF cache, or None
CacheLookup = Callable[[str], "Path | None"]
# tensor_loader(path) -> pack tensor
TensorLoader = Callable[[Path], Any]


def default_voices_dir() -> Path:
    env = os.environ.get("KOKORO_VOICES_DIR")
    if env:
        return Path(env)
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        base = Path(hf_home).parent
    else:
        base = Path.home() / ".cache"
    return base / "kokoro-voices"


class VoiceStore:
    def __init__(
        self,
        directory: Path,
        catalog: list[Voice],
        downloader: Downloader,
        tensor_loader: TensorLoader,
        cache_lookup: CacheLookup | None = None,
        default_voice: str = DEFAULT_VOICE,
    ) -> None:
        self.dir = Path(directory)
        self._catalog = {v.id: v for v in catalog}
        self._order = [v.id for v in catalog]
        self._download = downloader
        self._load_tensor = tensor_loader
        self._cache_lookup = cache_lookup
        self.default_voice = default_voice
        self._lock = threading.RLock()
        self.blends = BlendStore(self.dir, lambda: self._catalog, prefix=lambda voice_id: voice_id[:2])
        self._packs: dict[str, Any] = {}
        # Per-voice in-flight download guard, so two installs of one voice
        # don't both download. Downloads run *outside* `_lock`: holding it
        # across the network would freeze list_voices/pack (and with them all
        # synthesis) for the whole download.
        self._dl_locks: dict[str, threading.Lock] = {}
        self._fetcher: threading.Thread | None = None
        self.dir.mkdir(parents=True, exist_ok=True)
        self._migrate()
        self.blends.rename_unnamed()

    # -- paths / state ---------------------------------------------------

    def _pack_path(self, voice_id: str) -> Path:
        return self.dir / f"{voice_id}.pt"

    def has_pack(self, voice_id: str) -> bool:
        """Is the preset's pack on disk?"""
        return self._pack_path(voice_id).is_file()

    def _migrate(self) -> None:
        """One-time: adopt packs already in the HF cache."""
        marker = self.dir / MIGRATED_MARKER
        if marker.exists():
            return
        if self._cache_lookup is not None:
            for vid in self._order:
                if self.has_pack(vid):
                    continue
                try:
                    cached = self._cache_lookup(vid)
                    if cached:
                        self._copy_in(Path(cached), vid)
                except Exception:  # noqa: BLE001
                    logger.warning("migrating cached voice %s failed", vid, exc_info=True)
        marker.write_text("1")

    def _copy_in(self, src: Path, voice_id: str) -> None:
        dest = self._pack_path(voice_id)
        tmp = dest.with_name(f".{dest.name}.{secrets.token_hex(4)}.tmp")
        shutil.copyfile(src, tmp)
        os.replace(tmp, dest)

    # -- listing -----------------------------------------------------------

    def _preset_voice(self, voice_id: str) -> Voice:
        return self._catalog[voice_id].model_copy(
            update={
                "installed": True,
                "size_bytes": APPROX_PACK_BYTES,
                "removable": False,
            }
        )

    def list_voices(self) -> list[Voice]:
        with self._lock:
            out = [self._preset_voice(v) for v in self._order]
            return out + self.blends.list_voices()

    def get(self, voice_id: str) -> Voice | None:
        for v in self.list_voices():
            if v.id == voice_id:
                return v
        return None

    # -- install / delete --------------------------------------------------

    def _is_blend(self, voice_id: str) -> bool:
        return self.blends.components(voice_id) is not None

    def install(self, voice_id: str) -> Voice:
        with self._lock:
            if voice_id not in self._catalog:
                if self._is_blend(voice_id):
                    raise VoiceManagementError(400, f"{voice_id!r} is a blend; blends need no install")
                raise VoiceManagementError(404, f"unknown voice {voice_id!r}")
            if self.has_pack(voice_id):
                return self._preset_voice(voice_id)
            dl_lock = self._dl_locks.setdefault(voice_id, threading.Lock())
        with dl_lock:
            # Re-check: a concurrent install may have finished while we waited.
            if not self.has_pack(voice_id):
                try:
                    src = self._download(voice_id)  # slow; no store lock held
                    dest = self._pack_path(voice_id)
                    tmp = dest.with_name(f".{dest.name}.{secrets.token_hex(4)}.tmp")
                    shutil.copyfile(src, tmp)
                    with self._lock:  # only the swap + cache update
                        os.replace(tmp, dest)
                        self._packs.pop(voice_id, None)
                except VoiceManagementError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning("downloading voice %s failed", voice_id, exc_info=True)
                    raise VoiceManagementError(
                        502, f"downloading voice {voice_id!r} failed: {exc}"
                    ) from exc
        with self._lock:
            return self._preset_voice(voice_id)

    def delete(self, voice_id: str) -> None:
        with self._lock:
            if voice_id in self._catalog:
                raise VoiceManagementError(409, f"{voice_id!r} comes with Kokoro and cannot be removed")
            if not self.blends.delete(voice_id):
                raise VoiceManagementError(404, f"unknown voice {voice_id!r}")
            self._packs.pop(voice_id, None)

    def ensure_default(self) -> None:
        self.install(self.default_voice)

    def fetch_missing(self) -> None:
        """Downloads every preset pack that isn't here yet. Stops at the
        first failure (offline, most likely): the next load tries again, and
        until then a voice is downloaded when it is first used."""
        for voice_id in self._order:
            if self.has_pack(voice_id):
                continue
            try:
                self.install(voice_id)
            except VoiceManagementError:  # logged by `install`
                return

    def fetch_missing_in_background(self) -> None:
        with self._lock:
            if self._fetcher is not None and self._fetcher.is_alive():
                return
            self._fetcher = threading.Thread(target=self.fetch_missing, name="kokoro-voices", daemon=True)
            self._fetcher.start()

    # -- blends ------------------------------------------------------------

    def create_blend(self, name: str, components: list[BlendComponent], try_out: bool = False) -> Voice:
        self.blends.check(name, components, try_out)
        for c in components:
            self.install(c.voice)  # auto-install missing components (no lock held)
        return self.blends.create(name, components, try_out)

    # -- tensors -----------------------------------------------------------

    def pack(self, voice_id: str) -> Any:
        """The voice pack tensor for a preset or blend id. A preset
        whose pack isn't here yet is downloaded first."""
        if voice_id in self._catalog and not self.has_pack(voice_id):
            self.install(voice_id)  # may download; must not hold the lock
        with self._lock:
            cached = self._packs.get(voice_id)
            if cached is not None:
                return cached
            if voice_id in self._catalog:
                self.install(voice_id)  # no-op: it was downloaded above
                t = self._load_tensor(self._pack_path(voice_id))
            else:
                components = self.blends.components(voice_id)
                if components is None:
                    raise VoiceManagementError(404, f"unknown voice {voice_id!r}")
                t = None
                for c in components:
                    part = c.weight * self.pack(c.voice)
                    t = part if t is None else t + part
            if not is_try(voice_id):
                self._packs[voice_id] = t
            return t
