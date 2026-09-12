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
]

OcrMode = Literal["auto", "force", "off"]


class Chapter(BaseModel):
    id: str
    index: int
    title: str
    level: int = 1
    start_page: int
    block_ids: list[str] = Field(default_factory=list)


class Sentence(BaseModel):
    id: str
    block_id: str
    char_start: int
    char_end: int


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


class PipelineOptions(BaseModel):
    skip_captions: bool = False
    skip_footnotes: bool = False
    skip_tables: bool = False
    ocr: OcrMode = "auto"
    max_chunk_chars: int = 300
    min_chunk_chars: int = 60
