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


# --- strong-cue credits and numbered captions (Sapiens-style extraction) ----

from textpipe.epub import mark_credit_boxes  # noqa: E402
from textpipe.extract import Box, Line  # noqa: E402


def _boxes(*items):
    out = []
    for i, (kind, text) in enumerate(items):
        lines = [Line(text=text, bbox=(0, 0, 0, 0))] if text else []
        out.append(Box(index=i, boxclass=kind, bbox=(0, 0, 0, 0), max_fontsize=None, header_level=0, lines=lines))
    return out


def _marked(*items):
    boxes = _boxes(*items)
    mark_credit_boxes(boxes)
    return [b.boxclass for b in boxes]


def test_numbered_caption_then_photo_credit():
    got = _marked(
        ("image", ""),
        ("text", "The Upper Galilee Museum of Prehistory"),
        ("text", "7. First pet? A 12,000-year-old tomb found in northern Israel. It contains the skeleton of a fifty-year-old."),
        ("text", "Photo: The Upper Galilee Museum of Prehistory."),
    )
    assert got == ["image", "credit", "text", "credit"]


def test_multiple_numbered_captions_with_credits():
    got = _marked(
        ("image", ""),
        ("text", "42. Gold miners in California during the Gold Rush. In 1849 California built its fortunes on gold."),
        ("text", "Lithograph from a photo by Fishbourne & Gow, San Francisco, 1850s © Corbis."),
        ("text", "43. Facebook's headquarters near San Francisco. Today, California builds its fortunes on software."),
        ("text", "© Proehl Studios/Corbis."),
    )
    assert got == ["image", "text", "credit", "text", "credit"]


@pytest.mark.parametrize(
    "text",
    ["Illustration © Neil Gower.", "© Visual/Corbis.", "Photo by Jane Doe.", "Image: NASA.", "(c) Jane Doe"],
)
def test_strong_cue_credit_a_few_boxes_after_image(text):
    got = _marked(("image", ""), ("caption", "A cap."), ("text", "Another caption-ish line."), ("text", text))
    assert got[-1] == "credit"


def test_numbered_caption_not_rekinded_and_body_after_map_caption_stays():
    got = _marked(
        ("image", ""),
        ("caption", "Map 1. Homo sapiens conquers the globe."),
        ("text", "A lot hinges on this debate, and it is far from settled."),
    )
    assert got == ["image", "caption", "text"]


def test_prose_with_credit_word_stays_text():
    got = _marked(
        ("image", ""),
        ("text", "2. A caption."),
        ("text", "If the global pie stayed the same size, there was no margin for credit."),
    )
    assert got == ["image", "text", "text"]


def test_strong_cue_blocked_by_heading_or_distance():
    assert _marked(("image", ""), ("section-header", "Next"), ("text", "© Visual/Corbis."))[-1] == "text"
    assert _marked(("image", ""), *[("text", f"Body para {k}.") for k in range(5)], ("text", "© Visual/Corbis."))[-1] == "text"
    assert _marked(("text", "© Visual/Corbis."))[-1] == "text"


def test_first_text_after_image_listlike_not_a_caption():
    # "1. " directly after an image is a caption-equivalent only for the
    # credit check; the next line still needs a real credit shape.
    got = _marked(("image", ""), ("text", "1. Wash the rice."), ("text", "2. Boil the water for ten minutes."))
    assert got == ["image", "text", "text"]
