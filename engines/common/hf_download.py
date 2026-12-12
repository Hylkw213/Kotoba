"""Model downloads from the Hugging Face hub, with real progress.

`huggingface_hub.snapshot_download` reports progress only to a tqdm bar on
stderr. The engines' `/health` carries a `Progress(stage="downloading",
pct)`, which the Settings page shows while a voice model downloads (several
GB for Zonos 3 and VoxCPM2), so `snapshot` watches the bytes arriving in
the repository's blob folder instead and maps them onto `start..end`.

Offline, or when the hub can't be reached, a snapshot already in the cache
is used as it is (`local_files_only`), so an engine whose model is
downloaded starts without a network.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import threading
from pathlib import Path
from typing import Callable

logger = logging.getLogger("engine.download")

ProgressFn = Callable[[str, float], None]


def _matches(name: str, patterns: list[str] | None) -> bool:
    return not patterns or any(fnmatch.fnmatch(name, p) for p in patterns)


def _blobs_dir(repo_id: str) -> Path:
    from huggingface_hub import constants

    return Path(constants.HF_HUB_CACHE) / f"models--{repo_id.replace('/', '--')}" / "blobs"


def _dir_bytes(path: Path) -> int:
    total = 0
    try:
        with os.scandir(path) as it:
            for entry in it:
                try:
                    total += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    pass
    except OSError:
        return 0
    return total


def expected_bytes(repo_id: str, revision: str, patterns: list[str] | None) -> int | None:
    try:
        from huggingface_hub import HfApi

        info = HfApi().model_info(repo_id, revision=revision, files_metadata=True)
    except Exception:  # noqa: BLE001 -- offline: no total, no percentage
        return None
    return sum(s.size or 0 for s in info.siblings or [] if _matches(s.rfilename, patterns)) or None


def snapshot(
    repo_id: str,
    revision: str,
    allow_patterns: list[str] | None = None,
    progress_cb: ProgressFn | None = None,
    start: float = 0.0,
    end: float = 60.0,
) -> str:
    """The local folder of `repo_id` at `revision` (downloaded if needed)."""
    from huggingface_hub import snapshot_download

    marker = _marker_name(allow_patterns)
    try:
        local = snapshot_download(repo_id, revision=revision, allow_patterns=allow_patterns, local_files_only=True)
        if (Path(local) / marker).exists():
            return local
    except Exception:  # noqa: BLE001 -- not in the cache yet
        local = None

    total = expected_bytes(repo_id, revision, allow_patterns)
    blobs = _blobs_dir(repo_id)
    done = threading.Event()

    def watch() -> None:
        while not done.wait(0.5):
            if progress_cb and total:
                frac = min(1.0, _dir_bytes(blobs) / total)
                progress_cb("downloading", start + (end - start) * frac)

    watcher = threading.Thread(target=watch, daemon=True)
    if progress_cb:
        progress_cb("downloading", start)
        watcher.start()
    try:
        local = snapshot_download(repo_id, revision=revision, allow_patterns=allow_patterns)
    except Exception:
        if local is not None:  # offline, but a snapshot is there: try it
            logger.warning("couldn't reach the hub; using the cached %s as it is", repo_id)
            return local
        raise
    finally:
        done.set()
        if progress_cb:
            progress_cb("downloading", end)
    try:
        (Path(local) / marker).touch()
    except OSError:
        pass
    return local


def _marker_name(patterns: list[str] | None) -> str:
    """A snapshot folder only says files were *started*: this marker, written
    after a complete download of `patterns`, says they all arrived."""
    import hashlib

    key = "\0".join(sorted(patterns or ["*"]))
    return f".kotoba-complete-{hashlib.sha256(key.encode()).hexdigest()[:10]}"
