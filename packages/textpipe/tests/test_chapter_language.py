"""Per-chapter language (`Chapter.language`) and how the document's own
language is chosen for a bilingual book (`pipeline.detect_languages`)."""

from __future__ import annotations

from textpipe import pipeline
from textpipe.types import PipelineOptions

from .epub_builder import Doc, Toc, write_epub

ENGLISH = (
    "The old man who lived in the house on the hill had no friends, but every "
    "day he went out into the garden and talked to the birds that came from "
    "the forest to eat the seeds that he left for them on the ground. "
)
SPANISH = (
    "El hombre que vivía en la casa de la colina no tenía ningún amigo, pero "
    "todos los días salía al jardín y hablaba con los pájaros que llegaban "
    "desde el bosque para comer las semillas que él les dejaba en el suelo. "
)


def _book(tmp_path, chapters: list[tuple[str, str]], language: str):
    docs = [
        Doc(f"c{i}", f"c{i}.xhtml", f"<h1>{title}</h1><p>{body}</p>")
        for i, (title, body) in enumerate(chapters)
    ]
    toc = [Toc(f"c{i}.xhtml", title) for i, (title, _) in enumerate(chapters)]
    path = write_epub(tmp_path / "book.epub", docs, toc=toc, language=language, identifier="bilingual")
    text, _ = pipeline.run(path, PipelineOptions())
    return text


def test_chapters_get_their_own_language_and_the_book_its_main_one(tmp_path):
    text = _book(
        tmp_path,
        [("One", ENGLISH * 3), ("Uno", SPANISH * 2), ("Two", ENGLISH * 3), ("Tiny", "Hi.")],
        language="",
    )
    by_title = {ch.title: ch.language for ch in text.chapters}
    assert by_title == {"One": "en", "Uno": "es", "Two": "en", "Tiny": None}
    assert text.language == "en"


def test_main_language_is_by_words_not_by_first_chapter(tmp_path):
    text = _book(tmp_path, [("One", ENGLISH), ("Uno", SPANISH * 3), ("Dos", SPANISH * 3)], language="")
    assert text.language == "es"


def test_metadata_language_still_wins_for_the_book(tmp_path):
    text = _book(tmp_path, [("Uno", SPANISH * 3), ("One", ENGLISH)], language="en-GB")
    assert text.language == "en-GB"
    assert [ch.language for ch in text.chapters] == ["es", "en"]


def test_a_label_the_text_contradicts_loses(tmp_path):
    """A PDF printed from a browser has the browser's language in it."""
    assert _book(tmp_path, [("Uno", SPANISH * 3), ("Dos", SPANISH)], language="en-US").language == "es"


def test_a_label_that_cant_be_checked_stays(tmp_path):
    # Afrikaans looks like Dutch here; "Hi." says nothing.
    assert _book(tmp_path, [("Uno", SPANISH * 3)], language="af").language == "af"
    assert _book(tmp_path, [("Tiny", "Hi.")], language="fr").language == "fr"


def test_japanese_chapters_count_by_text_not_spaces(tmp_path):
    """A book half Japanese, half English by text: the Japanese, written
    without spaces, must not count as a handful of "words"."""
    from .language_samples import SAMPLES

    text = _book(tmp_path, [("一", SAMPLES["ja"] * 3), ("One", ENGLISH)], language="")
    assert [ch.language for ch in text.chapters] == ["ja", "en"]
    assert text.language == "ja"
