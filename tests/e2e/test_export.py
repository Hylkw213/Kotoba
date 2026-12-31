"""Exporting a book as MP3: made, downloaded and deleted in the export dialog."""

from __future__ import annotations

import urllib.request

from helpers import scaled, scaled_ms


def test_export_an_mp3(page, base_url, uploaded_doc, console_errors):
    uploaded_doc("samples/outline.pdf")
    page.click('button[aria-label="More playback options"]')
    page.get_by_role("menuitem", name="Export audiobook").click()
    page.wait_for_selector(".export-dialog", timeout=scaled_ms(5000))
    page.locator(".export-dialog").get_by_text("MP3", exact=True).click()
    page.click(".export-start")

    page.wait_for_selector(".exports-item-done", timeout=scaled_ms(120_000))
    href = page.get_attribute(".exports-item-done a[download]", "href")
    with urllib.request.urlopen(f"{base_url}{href}", timeout=scaled(10)) as resp:
        start = resp.read(3)
    assert start == b"ID3" or start[:1] == b"\xff", start

    page.click(".exports-item-done .exports-item-delete")
    page.locator(".exports-item-done").get_by_role("button", name="Delete", exact=True).click()
    page.wait_for_selector(".exports-item-done", state="detached", timeout=scaled_ms(5000))
    assert console_errors == []
