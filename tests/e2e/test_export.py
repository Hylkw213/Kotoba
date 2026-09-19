"""Export to MP3 via the "Download audiobook" dialog, covering the
progress/cancel/resume UI wired in `ExportsPanel.tsx`/`ExportDialog.tsx`/
`ProgressBar.tsx`.

Runs against a fresh `outline.pdf` uploaded via the `uploaded_doc` fixture
(deleted again at teardown) rather than a fixed, pre-existing dev-stack doc
id -- an earlier version of this test hardcoded `doc-59e1c91d2bd4`, assumed
to always exist in this dev stack's `data/`; that doc has since been
deleted (dev-stack data isn't a stable fixture), which 404s every PATCH
against it. A freshly uploaded doc also sidesteps the original reason for
picking a non-default voice (`af_bella`, to dodge already-cached audio for
the doc's default `af_heart` from other tests/exploration in this dev
stack) -- a brand new doc has no cached audio for ANY voice, but `af_bella`
is kept anyway since it's already verified to give a real, observably-paced
synthesis run (~1-5s/chunk for this doc, ~12 chunks) rather than switching
back to `af_heart` and re-verifying that.

Flow: start an MP3 export -> assert the `ProgressBar` (`role=progressbar`)
and a rate label appear -> Cancel -> assert "Resume" appears -> click
Resume -> assert the resumed job's initial progress is already > 0 (from
`resumed_from`, seeded by `useJobProgress`'s `initial` param) -> wait for
it to finish -> verify the download link resolves (200) -> delete the
export via the list's "x" button.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

import pytest

from helpers import ensure_engine_unloaded, engine_reachable, poll_until, scaled, scaled_ms

KOKORO_URL = "http://localhost:8101"
CHATTERBOX_URL = "http://localhost:8102"
QWEN3TTS_URL = "http://localhost:8103"


@pytest.fixture(autouse=True)
def _clean_engine_state() -> None:
    """Asserts/enforces the engine state this test's 15s "rate label"
    timing assumption depends on, up front, rather than assuming whatever
    ran earlier in the session left things clean: Kokoro (the engine this
    test actually synthesizes with) must be reachable, and Chatterbox/
    Qwen3-TTS (real GPU engines `test_engines.py` loads) must NOT be
    loaded -- a loaded-but-idle GPU engine left over from an earlier
    module slows Kokoro's own synthesis enough to blow the rate-label
    wait. `test_engines.py` already unloads both at its own module
    teardown (see `_unload_gpu_engines_after_module`); this is belt-and-
    suspenders so this module doesn't silently depend on running after
    that one, or on that fixture, to get a clean start."""
    assert engine_reachable(KOKORO_URL), f"kokoro not reachable at {KOKORO_URL}"
    ensure_engine_unloaded(CHATTERBOX_URL)
    ensure_engine_unloaded(QWEN3TTS_URL)


def _api_patch(base_url: str, path: str, body: dict) -> dict:
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=json.dumps(body).encode("utf-8"),
        method="PATCH",
        headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def test_export_mp3_cancel_resume(page, base_url, console_errors, uploaded_doc):
    doc_id = uploaded_doc("samples/outline.pdf")
    _run_test(page, base_url, console_errors, doc_id)


def _run_test(page, base_url: str, console_errors: list[str], doc_id: str) -> None:
    # Force a real (slow enough to interact with) synthesis run -- see
    # module docstring.
    doc = _api_patch(
        base_url,
        f"/api/docs/{doc_id}/settings",
        {"engine_id": "kokoro", "voice_id": "af_bella"},
    )
    assert doc["engine_id"] == "kokoro" and doc["voice_id"] == "af_bella"

    page.goto(f"{base_url}/#/doc/{doc_id}")
    page.wait_for_selector(".player-bar-toggle", timeout=scaled_ms(15_000))

    page.click(".reader-download-button")
    page.wait_for_selector(".export-dialog", timeout=scaled_ms(5000))
    page.click('input[value="mp3"]')
    page.click(".export-start")

    # ProgressBar appears with a rate label once synthesis is under way.
    page.wait_for_selector('[role="progressbar"]', timeout=scaled_ms(10_000))
    rate_label_el = poll_until(
        lambda: page.query_selector(".progress-bar-rate"),
        lambda el: el is not None,
        page,
        timeout_s=15.0,
        interval_ms=200,
    )
    assert rate_label_el is not None, "progress bar rate label never appeared"
    assert "×" in rate_label_el.inner_text(), f"rate label doesn't look right: {rate_label_el.inner_text()!r}"

    # Cancel the running job.
    cancel_btn = page.query_selector(".progress-bar-cancel")
    assert cancel_btn is not None, "cancel button not found in progress bar"
    cancel_btn.click()

    resume_btn = poll_until(
        lambda: page.query_selector(".exports-item-retry"),
        lambda el: el is not None and "Resume" in el.inner_text(),
        page,
        timeout_s=10.0,
        interval_ms=200,
    )
    assert resume_btn is not None, "'Resume' control never appeared after cancel"
    assert "Resume" in resume_btn.inner_text()

    cancelled_row = page.query_selector(".exports-item-cancelled")
    assert cancelled_row is not None, "cancelled row not found"
    # `ExportsPanel.cancelledStageLabel` renders a stage-aware label (e.g.
    # "Cancelled while synthesizing (62%)") using the last live SSE
    # snapshot's stage/fraction rather than the legacy 0-100 composite
    # `progress` number, whose per-stage caps (see `_legacy_progress_number`
    # in `services/export.py`) made e.g. 16% into decoding read as "86%".
    # Which stage this lands in isn't deterministic (depends on how far
    # synthesis got before the Cancel click above), so accept any of the
    # three real running stages rather than hardcoding one; the legacy
    # "Cancelled at N%" wording (used only when no real stage is known, e.g.
    # after a page reload loses the live SSE snapshot) must NOT appear here
    # -- this is the live in-session case the label helper is stage-aware
    # for.
    cancelled_text = cancelled_row.inner_text()
    assert re.search(r"Cancelled while (synthesizing|decoding|encoding) \(\d+%\)", cancelled_text), (
        f"cancelled row text doesn't look stage-aware: {cancelled_text!r}"
    )

    # Resume: re-submits the same format/settings; the new job should
    # start from wherever the cancelled run got to, not from zero.
    resume_btn.click()

    def _resumed_valuenow():
        el = page.query_selector('[role="progressbar"]')
        if el is None:
            return None
        raw = el.get_attribute("aria-valuenow")
        return int(raw) if raw is not None else None

    valuenow = poll_until(_resumed_valuenow, lambda v: v is not None, page, timeout_s=10.0, interval_ms=100)
    assert valuenow is not None and valuenow > 0, (
        f"resumed job's initial progress was not > 0 (aria-valuenow={valuenow}); "
        "resumed_from seeding may not be working"
    )

    # Wait for the resumed export to finish.
    done_row = None
    for _ in range(int(scaled(300))):
        done_row = page.query_selector(".exports-item-done")
        if done_row is not None:
            break
        page.wait_for_timeout(scaled_ms(1000))
    assert done_row is not None, "resumed export did not complete in time"

    download_link = done_row.query_selector(".exports-item-download")
    assert download_link is not None, "download link not found after export finished"
    href = download_link.get_attribute("href")
    assert href, "download link has no href"

    try:
        with urllib.request.urlopen(f"{base_url}{href}", timeout=10) as resp:
            assert resp.status == 200, f"download returned {resp.status}, expected 200"
    except urllib.error.URLError as exc:
        raise AssertionError(f"download link not reachable: {exc}")

    # Delete the finished export via the list's "x" button.
    delete_btn = done_row.query_selector(".exports-item-delete")
    assert delete_btn is not None, "delete button not found"
    delete_btn.click()

    confirm_btn = done_row.query_selector(".exports-item-confirm-yes")
    assert confirm_btn is not None, "confirm-yes button not found"
    confirm_btn.click()

    page.wait_for_function(
        "() => !document.querySelector('.exports-item-done')",
        timeout=scaled_ms(5000),
    )

    # The cancelled row from earlier is still there; the finished one is gone.
    assert page.query_selector(".exports-item-done") is None

    assert console_errors == [], f"console errors during export: {console_errors}"
