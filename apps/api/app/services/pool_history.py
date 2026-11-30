"""What engine pool size has held on this machine before, so the scaler can
go straight back to it instead of feeling its way up one cautious step at a
time after every restart.

While the pool sits at a size with no VRAM pressure, the scaler records a
sample every `SAMPLE_EVERY_S`: the size, and how much VRAM *other* apps were
using (the part of the card Kotoba doesn't control). `predict` answers "with
other apps using about this much now, what size has usually held?" -- the
most common size among samples whose `others_mb` is within
`OTHERS_TOLERANCE_MB` of now, preferring the larger size on a tie. Sizes
that keep getting lost to pressure never produce samples, so they're never
predicted.

Privacy: a sample is two numbers, the pool size and the total VRAM used by
everything that isn't Kotoba, rounded to `OTHERS_BUCKET_MB`. No app names,
processes, timestamps or anything else; CPU-only machines never scale, so
they record nothing. The `learn_pool_size` setting turns it off, and
turning it off deletes the file (`clear`).

Stored as a small JSON file in the data dir (`engine_pool_history.json`),
newest `MAX_SAMPLES` kept. Best effort throughout: an unreadable or
unwritable file just means no prediction.
"""

from __future__ import annotations

import json
import logging
import os
from collections import Counter
from pathlib import Path

logger = logging.getLogger(__name__)

SAMPLE_EVERY_S = 600.0
OTHERS_TOLERANCE_MB = 1536.0
OTHERS_BUCKET_MB = 512
MIN_SAMPLES = 1  # one sample = the size held for SAMPLE_EVERY_S
MAX_SAMPLES = 200
FILE_NAME = "engine_pool_history.json"


class PoolHistory:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.samples: list[dict] = []
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            # Only the two fields; anything else an older file carried
            # (timestamps) is dropped on the next write.
            self.samples = [
                {"size": s["size"], "others_mb": s["others_mb"]}
                for s in data.get("samples", [])
                if isinstance(s.get("size"), int) and isinstance(s.get("others_mb"), (int, float))
            ][-MAX_SAMPLES:]
        except (OSError, ValueError, AttributeError):
            self.samples = []

    def record(self, size: int, others_mb: float) -> None:
        self._load()
        bucket = round(float(others_mb) / OTHERS_BUCKET_MB) * OTHERS_BUCKET_MB
        self.samples.append({"size": int(size), "others_mb": bucket})
        self.samples = self.samples[-MAX_SAMPLES:]
        if self.path is None:
            return
        try:
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"samples": self.samples}), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            logger.debug("could not write %s", self.path, exc_info=True)

    def clear(self) -> None:
        """Forgets everything and deletes the file."""
        self.samples = []
        self._loaded = True
        if self.path is None:
            return
        for p in (self.path, self.path.with_suffix(".json.tmp")):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                logger.debug("could not delete %s", p, exc_info=True)

    def predict(self, others_mb: float | None) -> int | None:
        """The size that has usually held with other apps using about
        `others_mb`, or None without enough matching samples."""
        if others_mb is None:
            return None
        self._load()
        near = [s["size"] for s in self.samples if abs(s["others_mb"] - others_mb) <= OTHERS_TOLERANCE_MB]
        if len(near) < MIN_SAMPLES:
            return None
        counts = Counter(near)
        best = max(counts.values())
        return max(size for size, n in counts.items() if n == best)
