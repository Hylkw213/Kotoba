"""Unit tests for `services/progress.ProgressTracker` -- pure Python, no DB
or event loop needed. Uses a fake monotonic clock (a plain counter) so
rate/ETA assertions are exact instead of timing-flaky.
"""

from __future__ import annotations

from app.services.progress import ProgressTracker


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def test_fraction_uses_weight_not_unit_count():
    tracker = ProgressTracker(clock=FakeClock())
    # 3 chunks, wildly different lengths -- 1 done (10s of 100s total).
    tracker.start(3, "chunks", total_weight=100.0)
    tracker.advance(1, weight=10.0)
    assert tracker.done == 1
    assert tracker.total == 3
    assert tracker.fraction == 0.1  # weight-based, not 1/3


def test_fraction_falls_back_to_unit_count_without_weight():
    tracker = ProgressTracker(clock=FakeClock())
    tracker.start(4, "things")
    tracker.advance()
    tracker.advance()
    assert tracker.fraction == 0.5


def test_seed_done_sets_initial_fraction_without_advance():
    tracker = ProgressTracker(clock=FakeClock())
    tracker.start(10, "chunks", total_weight=200.0)
    tracker.seed_done(6, done_weight=124.0)
    assert tracker.done == 6
    assert tracker.fraction == 0.62
    # no advance() calls yet -- no rate signal.
    assert tracker.rate is None
    assert tracker.eta_s is None


def test_rate_reflects_recent_speed_not_whole_job_average():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(50, "audio_s", total_weight=50.0)

    # A slow start (1 unit/s)...
    for _ in range(3):
        clock.advance(1.0)
        tracker.advance(weight=1.0)

    # ...then it speeds up to 4 units/s for long enough to fully push the
    # slow samples out of the tracker's (maxlen=10) rate window.
    for _ in range(12):
        clock.advance(0.25)
        tracker.advance(weight=1.0)

    # Whole-job average would be 15 units / 6s = 2.5/s; the recent-window
    # rate should reflect the new, faster speed instead (~4/s).
    assert tracker.rate is not None
    assert tracker.rate > 3.5


def test_rate_label_uses_realtime_phrasing_for_audio_seconds_unit():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(10, "audio_s", total_weight=10.0)
    clock.advance(1.0)
    tracker.advance(weight=4.3)
    clock.advance(1.0)
    tracker.advance(weight=4.3)
    assert tracker.rate_label == "4.3× realtime"


def test_rate_label_uses_generic_phrasing_for_other_units():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(10, "chunks")
    clock.advance(1.0)
    tracker.advance(1)
    clock.advance(1.0)
    tracker.advance(1)
    assert tracker.rate_label == "1.00 chunks/s"


def test_eta_s_uses_remaining_weight_over_rate():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(10, "audio_s", total_weight=100.0)
    clock.advance(1.0)
    tracker.advance(weight=10.0)
    clock.advance(1.0)
    tracker.advance(weight=10.0)
    # rate = 10/s (recent window excludes the first sample), 80s remaining
    assert tracker.rate == 10.0
    assert tracker.eta_s == 8.0


def test_eta_s_is_none_before_enough_samples():
    tracker = ProgressTracker(clock=FakeClock())
    tracker.start(10, "chunks")
    assert tracker.eta_s is None
    tracker.advance(1)
    assert tracker.eta_s is None  # only one sample -- no interval yet


def test_snapshot_shape_and_stage_message():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(2, "chunks", total_weight=20.0, stage="synthesizing")
    clock.advance(1.0)
    tracker.advance(weight=10.0)
    tracker.set_stage("synthesizing", "synthesizing 1/2")
    snap = tracker.snapshot()
    assert snap == {
        "stage": "synthesizing",
        "interrupted_stage": None,
        "fraction": 0.5,
        "done": 1.0,
        "total": 2.0,
        "unit": "chunks",
        "rate": None,  # still only one sample
        "rate_label": None,
        "eta_s": None,
        "elapsed_s": 1.0,
        "message": "synthesizing 1/2",
    }


def test_fraction_clamped_to_one_even_if_actual_exceeds_estimate():
    tracker = ProgressTracker(clock=FakeClock())
    tracker.start(1, "chunks", total_weight=10.0)
    tracker.advance(1, weight=15.0)  # actual duration overshoots the estimate
    assert tracker.fraction == 1.0


def test_total_weight_defaults_to_total_units_when_omitted():
    tracker = ProgressTracker(clock=FakeClock())
    tracker.start(5, "chunks")
    tracker.advance(2)
    assert tracker.fraction == 0.4


def test_set_stage_without_total_only_relabels_keeps_counters():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(10, "chunks", total_weight=100.0)
    clock.advance(1.0)
    tracker.advance(2, weight=20.0)
    clock.advance(1.0)
    tracker.advance(1, weight=10.0)
    tracker.set_stage("synthesizing", "synthesizing 3/10 chunks")
    assert tracker.stage == "synthesizing"
    assert tracker.message == "synthesizing 3/10 chunks"
    # counters/rate window untouched by a message-only set_stage() call.
    assert tracker.done == 3
    assert tracker.total == 10
    assert tracker.fraction == 0.3
    assert tracker.rate is not None


def test_set_stage_with_total_resets_counters_and_rate_window_for_new_stage():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(10, "chunks", total_weight=100.0)
    clock.advance(1.0)
    tracker.advance(10, weight=100.0)
    assert tracker.fraction == 1.0

    # Switch into a new stage tracking a different quantity (seconds of
    # audio muxed, not chunks) -- done/total/fraction/rate must reflect
    # ONLY the new stage, not carry over the finished "chunks" stage.
    tracker.set_stage("encoding", "encoding", total=42.0, unit="s")
    assert tracker.stage == "encoding"
    assert tracker.message == "encoding"
    assert tracker.unit_label == "s"
    assert tracker.done == 0
    assert tracker.total == 42.0
    assert tracker.fraction == 0.0
    assert tracker.rate is None  # rate window cleared, no samples yet

    clock.advance(1.0)
    tracker.advance(11.0, weight=11.0)
    clock.advance(1.0)
    tracker.advance(10.0, weight=10.0)
    assert tracker.fraction == 0.5
    assert tracker.rate == 10.0
    assert tracker.rate_label == "10.0× realtime"  # unit_label "s" -> realtime phrasing


def test_set_stage_elapsed_s_not_reset_across_stage_switch():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(1, "chunks")
    clock.advance(5.0)
    tracker.set_stage("encoding", total=10.0, unit="s")
    assert tracker.elapsed_s == 5.0


def test_interrupted_stage_is_none_before_any_terminal_stage():
    tracker = ProgressTracker(clock=FakeClock())
    tracker.start(10, "chunks", total_weight=100.0)
    tracker.set_stage("synthesizing", "synthesizing 1/10 chunks")
    assert tracker.interrupted_stage is None
    assert tracker.snapshot()["interrupted_stage"] is None


def test_cancelled_stage_latches_interrupted_stage_and_keeps_fraction():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(10, "chunks", total_weight=100.0, stage="synthesizing")
    clock.advance(1.0)
    tracker.advance(3, weight=30.0)  # 30/100 -> fraction 0.3

    # A cancel handler calls set_stage("cancelled", ...) WITHOUT `total=`
    # (mirrors `_run_export`'s CancelledError handler) -- done/total/
    # fraction must keep reading the interrupted stage's own numbers.
    tracker.set_stage("cancelled", "cancelled at 3/10 chunks")

    assert tracker.stage == "cancelled"
    assert tracker.interrupted_stage == "synthesizing"
    assert tracker.done == 3
    assert tracker.total == 10
    assert tracker.fraction == 0.3

    snap = tracker.snapshot()
    assert snap["stage"] == "cancelled"
    assert snap["interrupted_stage"] == "synthesizing"
    assert snap["fraction"] == 0.3
    assert snap["done"] == 3
    assert snap["total"] == 10


def test_failed_stage_also_latches_interrupted_stage():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(5, "chunks", total_weight=50.0)
    tracker.set_stage("decoding", total=5.0, unit="chunks")
    clock.advance(1.0)
    tracker.advance(2, weight=2.0)  # 2/5 in the decoding stage

    tracker.set_stage("failed", "ffmpeg exploded")

    assert tracker.interrupted_stage == "decoding"
    snap = tracker.snapshot()
    assert snap["interrupted_stage"] == "decoding"
    assert snap["fraction"] == 0.4
    assert snap["done"] == 2
    assert snap["total"] == 5


def test_interrupted_stage_captures_the_correct_stage_through_multiple_switches():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(10, "chunks", total_weight=10.0)
    tracker.set_stage("decoding", total=10.0, unit="chunks")
    tracker.set_stage("encoding", total=42.0, unit="s")
    clock.advance(1.0)
    tracker.advance(21.0, weight=21.0)  # halfway through encoding

    tracker.set_stage("cancelled", "cancelled mid-encode")

    assert tracker.interrupted_stage == "encoding"
    assert tracker.snapshot()["fraction"] == 0.5


def test_interrupted_stage_reset_by_start():
    clock = FakeClock()
    tracker = ProgressTracker(clock=clock)
    tracker.start(1, "chunks")
    tracker.set_stage("failed", "boom")
    assert tracker.interrupted_stage is not None

    # A fresh start() (e.g. reusing the same tracker instance for a retry)
    # must clear the latch -- a new run's own cancel/fail should reflect
    # ITS stage, not a stale one from the previous run.
    tracker.start(1, "chunks")
    assert tracker.interrupted_stage is None
    assert tracker.snapshot()["interrupted_stage"] is None


def test_repeated_terminal_set_stage_keeps_first_interrupted_stage():
    tracker = ProgressTracker(clock=FakeClock())
    tracker.start(10, "chunks", total_weight=10.0)
    tracker.set_stage("synthesizing")
    tracker.set_stage("cancelled", "first cancel")
    assert tracker.interrupted_stage == "synthesizing"
    # A second set_stage("cancelled", ...) call (e.g. a relabel/retry of the
    # same terminal transition) must not overwrite the already-latched
    # interrupted stage with "cancelled" itself.
    tracker.set_stage("cancelled", "still cancelled")
    assert tracker.interrupted_stage == "synthesizing"
