"""Photo credit lines: detected (class token or position next to an image),
re-kinded to "credit"; skippable and chunked like captions (the global
skip_credits app setting decides at playback time whether they are spoken)."""

from __future__ import annotations

import pytest

from textpipe import pipeline
from textpipe.epub import extract_epub, looks_like_credit
from textpipe.types import PipelineOptions

from .test_epub import _write_epub_with_image

IMG = '<p class="image"><img src="images/pic.png" alt=""/></p>'


@pytest.mark.parametrize(
    "text",
    [
        "Robyn Beck/AFP via Getty Images",
        "Cahokia Mounds State Historic Site",
        "Author’s photograph",
        "photCL 215 (112), The Huntington Library, San Marino, California",
        "© The Trustees of the British Museum",
        "Courtesy of Martha Berry. PHOTOGRAPH BY DAVE BERRY",
    ],
)
def test_sandwiched_credits_detected(text):
    assert looks_like_credit(text, sandwiched=True)


@pytest.mark.parametrize(
    "text",
    [
        "Robyn Beck/AFP via Getty Images",
        "© The Trustees of the British Museum",
        "Courtesy of Martha Berry. PHOTOGRAPH BY DAVE BERRY",
        "Getty Images",
    ],
)
def test_unsandwiched_credits_with_cue_detected(text):
    assert looks_like_credit(text, sandwiched=False)


@pytest.mark.parametrize(
    "text",
    [
        "He stared at the sea.",
        "The photograph was taken yesterday.",
        "The mounds rose out of the plain, and the people who built them left no written record of why.",
        "Then the rain came.",
        "I took this photograph myself when we visited the site in the spring of that year, sadly.",
    ],
)
def test_prose_never_credit(text):
    assert not looks_like_credit(text, sandwiched=False)
    assert not looks_like_credit(text, sandwiched=True)


def test_unsandwiched_lowercase_phrase_rejected():
    assert not looks_like_credit("Chapter two begins here", sandwiched=False)


def test_sandwiched_prose_with_period_rejected():
    assert not looks_like_credit("The mounds are large.", sandwiched=True)
    assert not looks_like_credit("Mounds of earth.", sandwiched=True)


def _kinds(tmp_path, body):
    raw = extract_epub(_write_epub_with_image(tmp_path, body))
    return [b.boxclass for b in raw.pages[0].boxes]


def test_image_credit_caption(tmp_path):
    body = IMG + "<p>Robyn Beck/AFP via Getty Images</p><p class='caption'>#NoDAPL, 2016.</p>"
    assert _kinds(tmp_path, body) == ["image", "credit", "caption"]


def test_image_caption_credit(tmp_path):
    body = IMG + "<p class='caption'>Ruins, 1892.</p><p>© The Trustees of the British Museum</p>"
    assert _kinds(tmp_path, body) == ["image", "caption", "credit"]


def test_image_credit_then_body_needs_cue(tmp_path):
    body = IMG + "<p>Getty Images</p><p>Body paragraph follows here, and it goes on.</p>"
    assert _kinds(tmp_path, body) == ["image", "credit", "text"]


def test_body_paragraph_after_image_is_not_credit(tmp_path):
    body = IMG + "<p>The march began at dawn and the crowd grew all morning long.</p>"
    assert _kinds(tmp_path, body) == ["image", "text"]
    body = IMG + "<p>He stared at the sea.</p><p class='caption'>A cap.</p>"
    assert _kinds(tmp_path, body) == ["image", "text", "caption"]


def test_credit_far_from_image_untouched(tmp_path):
    body = "<p>Robyn Beck/AFP via Getty Images</p>" + IMG
    assert _kinds(tmp_path, body) == ["text", "image"]


def test_class_token_rule(tmp_path):
    body = "<p class='photocredit'>Some Name</p><p class='credit'>Another one</p>"
    raw = extract_epub(_write_epub_with_image(tmp_path, body))
    assert [b.boxclass for b in raw.pages[0].boxes] == ["credit", "credit"]


def test_credit_is_skippable_and_chunked(tmp_path):
    body = (
        IMG
        + "<p>Author’s photograph</p><p class='caption'>Moundville today.</p>"
        + "<p>The first real paragraph of the chapter is here.</p>"
    )
    path = _write_epub_with_image(tmp_path, body)
    for skip_captions in (False, True):
        doc, chunks = pipeline.run(path, PipelineOptions(skip_captions=skip_captions))
        credit = [b for b in doc.blocks if b.kind == "credit"]
        assert len(credit) == 1 and credit[0].skippable
        assert credit[0].text == "Author’s photograph"
        assert any("photograph" in c.text for c in chunks)
        owning = [c for c in chunks if c.block_id == credit[0].id]
        assert owning and owning[0].text == "Author’s photograph"
        assert any("first real paragraph" in c.text for c in chunks)
