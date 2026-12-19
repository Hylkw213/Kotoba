"""How fast each engine prepares audio on this computer.

"Times faster than real time": seconds of audio the engine makes per
second, all its replicas together, measured around every `/synthesize`
call (`EngineManager` reports each one here, with how many requests that
engine had in flight: Kokoro's pool runs several at once, each slower than
one alone, so one request's own rate would undersell it several times). The catalog's `speed` (engines.yaml) is the first guess, until
this computer has made enough audio with an engine to know its own
(`MIN_AUDIO_S`). Kept as a running average weighted towards recent calls
and saved to `engine_speed.json` in the data folder, so the estimate
survives a restart.

Used for the "about how long" next to each voice model, in Settings and
when preparing a book (ADR 0038).
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

logger = logging.getLogger(__name__)

# Was engine_speed.json, which held per-request rates (too low for a pool).
FILE_NAME = "engine_throughput.json"
# Audio an engine must have made here before its own number replaces the
# catalog's guess (a first chunk includes warming up).
MIN_AUDIO_S = 60.0
# Weight of the newest call in the running average, per second of audio:
# a 20 s chunk moves it by ~20% (capped), so it follows a change (another
# app on the GPU) within a few chunks without jumping on one odd one.
ALPHA_PER_AUDIO_S = 0.01
MAX_ALPHA = 0.3
SAVE_EVERY_S = 30.0


class EngineSpeed:
    def __init__(self, data_dir: Path | None) -> None:
        self._path = data_dir / FILE_NAME if data_dir is not None else None
        self._data: dict[str, dict[str, float]] = {}
        self._dirty = False
        self._saved_at = 0.0
        if self._path is not None:
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data = {
                        k: {"x": float(v["x"]), "audio_s": float(v["audio_s"])}
                        for k, v in raw.items()
                        if isinstance(v, dict) and "x" in v and "audio_s" in v
                    }
            except (OSError, ValueError, KeyError, TypeError):
                pass

    def record(self, key: str, audio_s: float, wall_s: float, parallel: int = 1) -> None:
        """One synthesis: `audio_s` of audio in `wall_s`, while the engine
        had `parallel` requests in flight (this one included). `key` is
        `<engine>:<device>` (a GPU and a CPU run of the same engine are
        different speeds)."""
        if audio_s <= 0 or wall_s <= 0:
            return
        x = audio_s / wall_s * max(1, parallel)
        cur = self._data.get(key)
        if cur is None:
            self._data[key] = {"x": x, "audio_s": audio_s}
        else:
            alpha = min(MAX_ALPHA, ALPHA_PER_AUDIO_S * audio_s)
            cur["x"] = (1 - alpha) * cur["x"] + alpha * x
            cur["audio_s"] += audio_s
        self._dirty = True
        if time.monotonic() - self._saved_at >= SAVE_EVERY_S:
            self.save()

    def measured(self, key: str) -> float | None:
        cur = self._data.get(key)
        if cur is None or cur["audio_s"] < MIN_AUDIO_S:
            return None
        return cur["x"]

    def latest(self, key: str) -> float | None:
        """The running average however little it is based on: for deciding
        how far ahead the player must be, a first measurement beats none."""
        cur = self._data.get(key)
        return cur["x"] if cur is not None else None

    def save(self) -> None:
        self._saved_at = time.monotonic()
        if self._path is None or not self._dirty:
            return
        try:
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data), encoding="utf-8")
            os.replace(tmp, self._path)
            self._dirty = False
        except OSError:
            logger.debug("couldn't save %s", self._path, exc_info=True)
