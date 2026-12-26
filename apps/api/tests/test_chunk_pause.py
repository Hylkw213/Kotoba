"""`services/chunk_pause.tail_pauses_ms`: baseline + the next played chunk's gap."""

from __future__ import annotations

from app.services.chunk_pause import CHUNK_PAUSE_MS, CONTINUATION_PAUSE_MS, tail_pauses_ms


def _c(i: int, gap: int = 0) -> dict:
    return {"id": f"c{i}", "index": i, "gap_before_ms": gap}


def test_baseline_for_plain_chunks_and_last_chunk():
    p = tail_pauses_ms([_c(0), _c(1), _c(2)])
    assert p == {"c0": CHUNK_PAUSE_MS, "c1": CHUNK_PAUSE_MS, "c2": CHUNK_PAUSE_MS}


def test_paragraph_and_heading_gap_land_on_the_previous_chunk():
    p = tail_pauses_ms([_c(0), _c(1, 400), _c(2, 1000)])
    assert p["c0"] == CHUNK_PAUSE_MS + 400
    assert p["c1"] == CHUNK_PAUSE_MS + 1000
    assert p["c2"] == CHUNK_PAUSE_MS  # last chunk: its own gap is not a tail


def test_skipped_next_chunk_is_looked_through():
    p = tail_pauses_ms([_c(0), _c(1, 400), _c(2, 1000)], skipped_ids={"c1"})
    assert p["c0"] == CHUNK_PAUSE_MS + 1000
    assert p["c2"] == CHUNK_PAUSE_MS


def test_unsorted_input_and_trailing_skipped_chunk():
    p = tail_pauses_ms([_c(2, 400), _c(0), _c(1, 400)], skipped_ids={"c2"})
    assert p["c0"] == CHUNK_PAUSE_MS + 400
    assert p["c1"] == CHUNK_PAUSE_MS  # nothing played after it


def _s(i: int, sids: list[str], gap: int = 0) -> dict:
    return {"id": f"c{i}", "index": i, "gap_before_ms": gap, "sentence_ids": sids}


def test_continuation_chunk_gets_small_pause():
    p = tail_pauses_ms([_s(0, ["a", "b"]), _s(1, ["b", "c"]), _s(2, ["d"])])
    assert p["c0"] == CONTINUATION_PAUSE_MS
    assert p["c1"] == CHUNK_PAUSE_MS
    assert p["c2"] == CHUNK_PAUSE_MS


def test_the_next_part_of_a_long_sentence_gets_a_small_pause():
    p = tail_pauses_ms([_s(0, ["a"]), {**_s(1, ["b"]), "continues": True}, _s(2, ["c"])])
    assert p["c0"] == CONTINUATION_PAUSE_MS
    assert p["c1"] == CHUNK_PAUSE_MS


def test_continuation_ignores_gap_and_spans_skipped_chunk():
    p = tail_pauses_ms([_s(0, ["a"]), _s(1, ["x"], 400), _s(2, ["a", "b"], 400)], skipped_ids={"c1"})
    assert p["c0"] == CONTINUATION_PAUSE_MS
    # skipped chunk itself still decided by the next played chunk
    assert p["c1"] == CHUNK_PAUSE_MS + 400


def test_sentence_and_paragraph_boundaries_unchanged():
    p = tail_pauses_ms([_s(0, ["a"]), _s(1, ["b"]), _s(2, ["c"], 400)])
    assert p["c0"] == CHUNK_PAUSE_MS
    assert p["c1"] == CHUNK_PAUSE_MS + 400
