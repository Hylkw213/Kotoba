"""`pipeline.run(early_cb=...)`: the start of a long book, handed over while
the sentences of the rest are still being found (#73)."""

import pytest

from textpipe import pipeline, sentences

from .epub_builder import Doc, Toc, write_epub

P = "The lamp went out at nine, and nobody in the house said a word about it. Then the bell rang twice. "


def _book(tmp_path, chapters):
    path = tmp_path / "book.epub"
    docs = [
        Doc(f"c{i}", f"c{i}.xhtml", f"<h1>{title}</h1>" + "".join(f"<p>{p}</p>" for p in paragraphs))
        for i, (title, paragraphs) in enumerate(chapters)
    ]
    return write_epub(path, docs, toc=[Toc(f"c{i}.xhtml", title) for i, (title, _) in enumerate(chapters)])


@pytest.fixture(autouse=True)
def fast_sentences(monkeypatch):
    """Cuts at ". ": what is tested here doesn't depend on the model."""
    def split(text):
        out, pos = [], 0
        for part in text.split(". "):
            if part.strip():
                out.append((pos, min(len(text), pos + len(part) + 1)))
            pos += len(part) + 2
        return out

    calls = []

    def split_many(texts, background=False):
        calls.append((len(texts), background))
        return map(split, texts)

    monkeypatch.setattr(sentences, "split_many", split_many)
    return calls


def _run(path):
    got = []
    text, chunks = pipeline.run(path, early_cb=got.append)
    return got, text, chunks


def test_early_part_is_exactly_how_the_book_begins(tmp_path, fast_sentences):
    chapters = [("Contents", ["One", "Two"]), ("Part One", [])]
    chapters += [(f"Chapter {i}", [P * 4] * 15) for i in range(1, 14)]
    got, text, chunks = _run(_book(tmp_path, chapters))
    assert len(got) == 1
    early = got[0]
    assert early.text.chapters[-1].title == "Chapter 1"  # not just the contents and "Part One"
    n = len(early.text.blocks)
    assert early.text.blocks == text.blocks[:n] and all(b.sentences for b in early.text.blocks)
    assert early.chunks == chunks[: len(early.chunks)]
    assert early.text.language == text.language == "en"
    assert early.total_words == sum(len(b.text.split()) for b in text.blocks)
    # Every block was split once, the rest of them at a low priority.
    assert fast_sentences == [(n, False), (len(text.blocks) - n, True)]
    # Passing a callback changes nothing about the result.
    assert pipeline.run(tmp_path / "book.epub") == (text, chunks)


def test_early_part_stops_inside_a_very_long_chapter(tmp_path):
    got, text, _ = _run(_book(tmp_path, [("The Only Chapter", [P * 4] * 250)]))
    assert 20_000 <= got[0].text.blocks[-1].char_end < 21_000
    assert len(got[0].text.chapters) == 1
    assert got[0].text.chapters[0].block_ids == [b.id for b in got[0].text.blocks]
    assert len(text.chapters[0].block_ids) == len(text.blocks)


def test_short_book_has_no_early_part(tmp_path, fast_sentences):
    got, text, _ = _run(_book(tmp_path, [(f"Chapter {i}", [P * 4] * 5) for i in range(1, 9)]))
    assert got == []
    assert fast_sentences == [(len(text.blocks), False)]


def test_background_split_gives_the_same_sentences(monkeypatch):
    monkeypatch.undo()  # the real `split_many`
    texts = [P * 2, "", P * 60, "Dr. Smith came in. He sat down."]
    assert list(sentences.split_many(texts, background=True)) == [sentences.split_sentences(t) for t in texts]
