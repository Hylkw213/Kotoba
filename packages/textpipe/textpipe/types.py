"""Pydantic data model shared across the textpipe pipeline.

Coordinate-space conventions (not pinned down explicitly by the plan, chosen
here for internal consistency and documented so downstream consumers agree):

- ``DocumentText`` text is the *global* document text: the concatenation of
  every block's ``text`` in reading order, joined by ``"\\n\\n"``.
- ``Block.char_start`` / ``Block.char_end`` are offsets into that global text.
- ``Sentence.char_start`` / ``Sentence.char_end`` are *also* offsets into the
  global document text (i.e. already shifted by the owning block's
  ``char_start``), so sentences, blocks and chunks all share one coordinate
  space and can be compared/sorted directly.
- ``Chunk.char_start`` / ``Chunk.char_end`` are likewise global-text offsets;
  ``Chunk.text`` is the (whitespace-joined) source text for that span.
- ``NormalizedText`` (produced by ``normalize.py`` from a single chunk's
  ``text``) uses spans relative to *that chunk's own text*, i.e.
  ``src_start``/``src_end`` are 0-based offsets into ``chunk.text``, not into
  the global document text. Callers that need global offsets add
  ``chunk.char_start``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

BoxKind = Literal[
    "title",
    "section-header",
    "text",
    "list-item",
    "caption",
    "footnote",
    "table",
    "metadata",
    # Photo/illustration credit line ("Robyn Beck/AFP via Getty Images").
    # skippable=True and chunked like a caption; skipped at playback time by
    # the global skip_credits app setting (not a per-document skip_* toggle).
    "credit",
    # An entry of a reference list / bibliography (layout.mark_references).
    "reference",
    # Never chunked/spoken (skippable=True, unconditionally -- not gated by
    # any skip_* toggle, unlike every other skippable kind above). Carries
    # image_path/alt/width/height instead of a real `text` (always "").
    # Placement is document order, which naturally puts it immediately
    # before a following caption/figcaption block -- see epub.py/extract.py.
    "image",
    # A code listing. Never chunked/spoken either, and has no sentences; its
    # `text` keeps its line breaks and spaces.
    "code",
]

OcrMode = Literal["auto", "force", "off"]


class Chapter(BaseModel):
    id: str
    index: int
    title: str
    level: int = 1
    start_page: int
    block_ids: list[str] = Field(default_factory=list)
    # The chapter's own language (`textpipe.language.detect_language` over
    # its spoken text), None when it is too short or ambiguous to tell. Can
    # differ from `DocumentText.language` in a bilingual book.
    language: str | None = None


class Sentence(BaseModel):
    id: str
    block_id: str
    char_start: int
    char_end: int
    # Not a sentence of its own but the next part of the one before it, which
    # was too long to follow as a whole (`sentence_parts.py`).
    continues: bool = False


class Emphasis(BaseModel):
    """Italic or bold text. ``start``/``end`` are offsets into the block's
    own ``text``, not into the document's. Text that is both has two, which
    may overlap partly."""

    start: int
    end: int
    style: Literal["italic", "bold"]


class Block(BaseModel):
    id: str
    chapter_id: str
    kind: BoxKind
    page: int
    skippable: bool = False
    text: str
    char_start: int
    char_end: int
    sentences: list[Sentence] = Field(default_factory=list)
    # For display only: `text` is plain, so nothing spoken, and no offset or
    # `text_hash`, depends on it. Always empty for a PDF, and missing in a
    # text.json from before it existed (a re-extract adds it).
    emphasis: list[Emphasis] = Field(default_factory=list)
    # Only ever set for kind=="image" (None for every other kind).
    # `image_path` is relative to the document's output dir, e.g.
    # "images/ab12cd34ef56.jpg" -- content-hash-named so identical image
    # bytes reused across a document (e.g. a repeated logo) dedupe to one
    # file. Set even when no `assets_dir` was passed to `pipeline.run`
    # (the bytes then simply aren't written to disk) so golden/unit tests
    # can assert on it without touching the filesystem.
    image_path: str | None = None
    alt: str | None = None
    width: int | None = None
    height: int | None = None


class Chunk(BaseModel):
    id: str
    index: int
    chapter_id: str
    block_id: str
    sentence_ids: list[str] = Field(default_factory=list)
    char_start: int
    char_end: int
    text: str
    normalized_text: str
    text_hash: str
    gap_before_ms: int = 0
    is_heading: bool = False
    # Starts in the middle of a sentence: no pause before it.
    continues: bool = False
    # The language `normalized_text` was normalized for (its chapter's,
    # else the book's; None: unknown, read as English). Needed to normalize
    # `text` the same way again (`apps/api` word timings).
    language: str | None = None


class NormalizedText(BaseModel):
    """Result of normalize.py applied to one chunk's source text.

    ``spans`` is a list of ``(norm_start, norm_end, src_start, src_end)``
    tuples. They partition ``text`` (norm side) into contiguous, non-empty
    ranges; every span's ``src_start``/``src_end`` index into the source
    chunk text that was normalized. Spans are monotonically increasing on
    both sides.
    """

    text: str
    spans: list[tuple[int, int, int, int]] = Field(default_factory=list)


class DocumentText(BaseModel):
    title: str
    page_count: int
    chapters: list[Chapter] = Field(default_factory=list)
    blocks: list[Block] = Field(default_factory=list)
    # Canonical language tag (e.g., "en", "en-US", "es", "pt-BR") from
    # normalize_language_tag, sourced from document metadata if available,
    # otherwise detected from text content via heuristic stopword analysis.
    language: str | None = None


class PipelineOptions(BaseModel):
    skip_captions: bool = False
    skip_footnotes: bool = False
    skip_tables: bool = False
    # Covers "metadata"-kind blocks: EPUB front matter (epub:type-tagged
    # copyright/titlepage/dedication/... sections, and now also the
    # heuristically-reclassified plain-<p> front matter -- see
    # layout.mark_epub_front_matter) plus the PDF page-0
    # author/affiliation/copyright reclassification (layout.
    # mark_page0_front_matter). Separate from skip_footnotes -- footnotes
    # and front matter are different kinds of "cruft a listener doesn't
    # need read aloud" and a caller may want to skip one but not the other.
    skip_front_matter: bool = False
    skip_references: bool = False
    # The book's language as the user set it: every chunk is normalized for
    # it and scanned pages are read in it. None = detect. What was detected
    # is in `DocumentText.language` either way.
    language: str | None = None
    ocr: OcrMode = "auto"
    max_chunk_chars: int = 300
    min_chunk_chars: int = 60
    # Used by `pipeline._guess_title` only when the PDF carries neither
    # `/Title` metadata nor a plausible first heading box. MUST NOT be
    # derived from the on-disk pdf path -- the API always runs extraction
    # against the stored copy `data/docs/<id>/source.pdf`, so callers that
    # want a sensible fallback (the API: the original upload filename
    # stem; the CLI: its own pdf path's stem) pass it explicitly here.
    fallback_title: str = ""
