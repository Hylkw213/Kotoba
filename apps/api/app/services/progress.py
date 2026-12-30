"""Reusable progress/ETA tracking for long-running jobs.

`services/export.py`'s synthesis loop is the first (and, as of this
writing, only) caller, but this module is deliberately generic and has no
`app.*` imports of its own -- the plan calls for `extraction.py` and the
scheduler to eventually report progress the same way, so nothing here
should assume "chunks" or "audio seconds" specifically.

Two related but distinct quantities are tracked side by side:

- a plain **unit** count (`done`/`total` in `snapshot()`) -- e.g. "3 of 12
  chunks" -- for a friendly, stable progress label that never regresses
  just because later chunks turned out longer/shorter than expected.
- an optional **weight** total (e.g. each chunk's audio duration in
  seconds) that `fraction`/`rate`/`eta_s` are computed from instead, when
  supplied -- "3 of 12 chunks done" doesn't tell you how far through the
  actual *work* you are when chunks vary wildly in length, but "40 of 300
  estimated audio-seconds" does. When no weight is given to `start()`/
  `advance()`, weight defaults to the unit count itself, so a tracker with
  no separate weighting concept still works with plain `advance()` calls
  and behaves like a simple N-of-M counter.

`rate`/`eta_s` are computed from an EMA-ish window over the last
`_RATE_WINDOW` `advance()` calls -- the *current* speed -- rather than
`done_weight / elapsed_s` (the whole-job average), which reacts far too
slowly to e.g. an engine warming up, a run of unusually short/long chunks,
or the hand-off from synthesis to encoding.
"""

from __future__ import annotations

from collections import deque
from time import monotonic
from typing import Callable

# How many recent `advance()` calls the rate/ETA estimate averages over.
# Small enough to track a real shift in speed within a few chunks, large
# enough that one unusually slow/fast chunk doesn't swing the ETA wildly.
_RATE_WINDOW = 10


class ProgressTracker:
    """Not thread-safe; intended for use from a single asyncio task, the
    same way the job it's tracking runs on one."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or monotonic
        self.unit_label = "items"
        self.weight_unit = "items"
        self._total_units = 0.0
        self._done_units = 0.0
        self._total_weight = 0.0
        self._done_weight = 0.0
        self._stage = "pending"
        self._message: str | None = None
        self._started_at: float | None = None
        # (timestamp, weight) pairs for the most recent `advance()` calls.
        self._recent: deque[tuple[float, float]] = deque(maxlen=_RATE_WINDOW)
        # The stage that was active right before the CURRENT stage was set
        # (updated on every `set_stage()` call) -- `_interrupted_stage`
        # below is derived from this the moment a terminal stage is
        # entered, and is what actually gets exposed on `snapshot()`.
        self._previous_stage: str | None = None
        # The stage that was active when a terminal ("cancelled"/"failed")
        # stage was FIRST entered -- e.g. "synthesizing"/"decoding"/
        # "encoding" for an export cancelled mid-run. `None` until then,
        # and reset back to `None` by `start()`. See `set_stage()`.
        self._interrupted_stage: str | None = None

    # -- setup -------------------------------------------------------------

    def start(
        self,
        total_units: float,
        unit_label: str = "items",
        *,
        total_weight: float | None = None,
        weight_unit: str | None = None,
        stage: str = "running",
    ) -> None:
        """Begins (or restarts) tracking. `total_units` is the plain count
        (e.g. "12" chunks); `total_weight` is the weighted total
        `fraction`/`eta_s` are computed against (e.g. estimated total
        audio-seconds across all chunks) -- defaults to `total_units` when
        omitted. `weight_unit` tracks what unit the weight is measured in
        (e.g. "audio_s" for audio-seconds) -- used by `rate_label` to decide
        whether to label "× realtime" or show a generic rate; defaults to
        `unit_label` when omitted."""
        self.unit_label = unit_label
        self.weight_unit = weight_unit if weight_unit is not None else unit_label
        self._total_units = total_units
        self._done_units = 0.0
        self._total_weight = total_weight if total_weight is not None else total_units
        self._done_weight = 0.0
        self._stage = stage
        self._message = None
        self._started_at = self._clock()
        self._recent.clear()
        self._previous_stage = None
        self._interrupted_stage = None

    def seed_done(self, done_units: float, *, done_weight: float | None = None) -> None:
        """Marks work as already complete before any `advance()` call --
        e.g. an export resuming from cached chunk audio starts at a
        nonzero fraction instead of 0%. Must be called after `start()`.
        Does not feed the rate EMA: there's no wall-clock interval to
        attribute this work to."""
        self._done_units = done_units
        self._done_weight = done_weight if done_weight is not None else done_units

    # -- progress ------------------------------------------------------

    def advance(self, units_done: float = 1.0, *, weight: float | None = None) -> None:
        """Records one item's completion. `units_done` is this item's own
        contribution to the plain unit count (almost always `1`, one more
        chunk done); `weight` is this item's contribution to the tracked
        total (e.g. its audio duration in seconds) -- defaults to
        `units_done` when omitted, so a tracker with no weighting concept
        just works with `advance()`."""
        amount = weight if weight is not None else units_done
        self._done_units += units_done
        self._done_weight += amount
        self._recent.append((self._clock(), amount))

    def forget_rate(self) -> None:
        """No rate or ETA until two more `advance()` calls: for a job that
        stops working for a while, or that time would count as its speed."""
        self._recent.clear()

    def set_stage(
        self,
        stage: str,
        message: str | None = None,
        *,
        total: float | None = None,
        total_weight: float | None = None,
        unit: str | None = None,
        weight_unit: str | None = None,
    ) -> None:
        """Switches to `stage` (and optional `message`).

        Called with just `stage`/`message` (the original signature), this
        only relabels the current stage -- the running unit/weight
        counters and rate window are untouched, e.g. updating
        "synthesizing 3/12 chunks" -> "synthesizing 4/12 chunks" within
        the same stage.

        Pass `total` when the new stage tracks a DIFFERENT quantity than
        the one before it -- e.g. going from "synthesizing" (chunks) to
        "encoding" (seconds of audio muxed): `done`/`total` (and the
        weighted total `fraction`/`eta_s` are computed against) reset to
        `0`/`total`, and the rate window clears, so the new stage's
        fraction/rate/ETA reflect only ITS OWN progress rather than
        picking up where the previous stage's counters left off. `unit`
        relabels `unit_label` to match (e.g. `"s"`) -- pass it whenever
        `total` is, since a leftover unit label from the prior stage would
        otherwise mislabel the new one; it can also be passed alone (no
        `total`) to just relabel without resetting. `total_weight` sets the
        weighted total separately (defaults to `total` when omitted, so
        e.g. tracking chunks but weighting by audio-seconds). `weight_unit`
        tracks what unit the weight is measured in.

        `elapsed_s` is deliberately NOT reset here -- it stays anchored to
        the job's overall `start()`, so it keeps growing across stage
        transitions instead of restarting at each one.

        Also records `previous_stage` (whatever `stage` was before this
        call) and, the first time `stage` is a terminal `"cancelled"`/
        `"failed"` value, latches it as `interrupted_stage` -- e.g. a
        cancel landing mid-"decoding" makes `interrupted_stage ==
        "decoding"` from then on, surfaced on `snapshot()`. `done`/`total`/
        `fraction` are untouched by this call (no `total=` is passed for a
        cancel/fail transition), so they keep reading the INTERRUPTED
        stage's own numbers -- that's what makes "the fraction at
        interruption" available on the very same snapshot.
        """
        previous_stage = self._stage
        if stage in ("cancelled", "failed") and previous_stage not in ("cancelled", "failed"):
            self._interrupted_stage = previous_stage
        self._previous_stage = previous_stage
        self._stage = stage
        self._message = message
        if total is not None:
            self._total_units = total
            self._done_units = 0.0
            self._total_weight = total_weight if total_weight is not None else total
            self._done_weight = 0.0
            self._recent.clear()
        if unit is not None:
            self.unit_label = unit
        if weight_unit is not None:
            self.weight_unit = weight_unit

    # -- read-only state -----------------------------------------------

    @property
    def stage(self) -> str:
        return self._stage

    @property
    def message(self) -> str | None:
        return self._message

    @property
    def interrupted_stage(self) -> str | None:
        """The stage that was active right before a terminal `"cancelled"`/
        `"failed"` stage was entered, or `None` if the job hasn't hit a
        terminal stage (yet). See `set_stage()`."""
        return self._interrupted_stage

    @property
    def done(self) -> float:
        return self._done_units

    @property
    def total(self) -> float:
        return self._total_units

    @property
    def fraction(self) -> float:
        if self._total_weight <= 0:
            return 0.0
        return max(0.0, min(1.0, self._done_weight / self._total_weight))

    @property
    def elapsed_s(self) -> float:
        if self._started_at is None:
            return 0.0
        return self._clock() - self._started_at

    @property
    def rate(self) -> float | None:
        """Weighted units per wall-second, from the recent window only.
        For an export tracked in audio-seconds, this number IS the
        realtime factor: audio-seconds produced per compute-second."""
        if len(self._recent) < 2:
            return None
        times = [t for t, _ in self._recent]
        weights = [w for _, w in self._recent]
        span = times[-1] - times[0]
        if span <= 0:
            return None
        # The first sample's own weight was produced over an interval that
        # started before this window (unknown duration) -- only the
        # weights *after* it correspond to the measured `span`.
        return sum(weights[1:]) / span

    @property
    def rate_label(self) -> str | None:
        r = self.rate
        if r is None:
            return None
        # Check weight_unit first (explicit indicator of weight semantics),
        # then unit_label (backward compat for code that doesn't set weight_unit).
        if self.weight_unit in ("audio_s", "s", "seconds") or self.unit_label in ("audio_s", "s", "seconds"):
            return f"{r:.1f}× realtime"
        return f"{r:.2f} {self.unit_label}/s"

    @property
    def eta_s(self) -> float | None:
        r = self.rate
        if r is None or r <= 0:
            return None
        remaining = max(0.0, self._total_weight - self._done_weight)
        return remaining / r

    def snapshot(self) -> dict:
        """Stable-shape dict, safe to `json.dumps` into `jobs.progress_json`
        or publish as-is on an SSE event."""
        rate = self.rate
        eta = self.eta_s
        return {
            "stage": self._stage,
            "interrupted_stage": self._interrupted_stage,
            "fraction": round(self.fraction, 4),
            "done": round(self._done_units, 3),
            "total": round(self._total_units, 3),
            "unit": self.unit_label,
            "rate": round(rate, 4) if rate is not None else None,
            "rate_label": self.rate_label,
            "eta_s": round(eta, 1) if eta is not None else None,
            "elapsed_s": round(self.elapsed_s, 1),
            "message": self._message,
        }
