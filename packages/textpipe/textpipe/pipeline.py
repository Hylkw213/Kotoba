"""Top-level orchestration: PDF -> (DocumentText, list[Chunk]).

Stages, in order: extract -> OCR (if needed) -> layout classification ->
chapter detection -> draft block assembly (clean text + cross-page
stitching) -> chapter assignment -> Block/Sentence construction -> chunking.

Finding the sentences takes most of the time. `run` can hand over the start
of a long book before the rest is done (`early_cb`): block, sentence and
chunk ids and all offsets depend only on the text before them, so what it
gets is exactly how the finished book begins.
"""

from __future__ import annotations

import json
import warnings
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import clean, images, layout, ocr, ocr_language, positions, sentences, structure
from .body_start import BodyStart, find_body_start
from .chunk import chunk_block
from .ebook import is_ebook
from .epub import extract_epub
from .extract import RawDocument, extract_document
from .language import count_words, detect_language, label_is_wrong, normalize_language_tag
from .sentence_parts import split_parts
from .types import Block, Chapter, Chunk, DocumentText, Emphasis, PipelineOptions, Sentence
from .structure import ChapterSeed

ProgressCallback = Callable[[str, int, int], None]


@dataclass
class EarlyText:
    """The start of a book whose other sentences are still being found."""

    text: DocumentText  # complete chapters, or the start of a long one
    chunks: list[Chunk]
    total_words: int  # of the whole book
    # Where the story starts, judged on the whole book (None: nothing to skip).
    body_start: BodyStart | None


EarlyCallback = Callable[[EarlyText], None]

# The early part runs to the first chapter end at least this far past the
# start of the story (about 5 minutes of listening, so a "Part One" page
# isn't all there is), and no further than the second number.
_EARLY_MIN_CHARS = 4_000
_EARLY_MAX_CHARS = 20_000
# Less text than this after it is not worth opening the book twice for.
_EARLY_MIN_REST_CHARS = 40_000


@dataclass
class DraftBlock:
    kind: str
    page: int
    skippable: bool
    text: str
    box_ref: tuple[int, int]
    chapter_index: int = -1
    # Only ever set for kind=="image" -- see types.Block's matching fields.
    image_path: str | None = None
    alt: str | None = None
    img_width: int | None = None
    img_height: int | None = None
    emphasis: list[tuple[int, int, str]] = field(default_factory=list)
    # Every box the text was made from: more than `box_ref` when stitched.
    box_refs: list[tuple[int, int]] = field(default_factory=list)


# Total, post-dedup/post-downscale image bytes a single document may embed
# before further images are silently dropped (still classified/detected,
# just not written/linked) -- guards against a pathological EPUB/PDF
# blowing up a document's `images/` dir and the reader's page weight.
MAX_TOTAL_IMAGE_BYTES = 200 * 1024 * 1024


def _finalize_images(raw: RawDocument, assets_dir: Path | None) -> None:
    """Mutates `raw` in place: for every box.boxclass == "image" box in
    document order, content-hashes its bytes (deduping identical images to
    one path/file -- e.g. a repeated logo), enforces `MAX_TOTAL_IMAGE_
    BYTES` across the whole document (warns once and drops -- role="drop",
    so it never becomes a Block -- every image after the cap is hit), and,
    when `assets_dir` is given, writes each unique image's bytes there
    (skipping a write if that exact hash's file already exists, e.g. a
    previous extraction already wrote it). Always sets `box.image_path`
    (a "images/<hash>.<ext>"-shaped relative path) for every box that
    survives, regardless of whether `assets_dir` was given -- so golden/
    unit tests can assert on it without touching the filesystem.
    """
    path_by_hash: dict[str, str] = {}
    total_bytes = 0
    cap_hit = False
    assets_path = Path(assets_dir) if assets_dir is not None else None
    for page in raw.pages:
        for box in page.boxes:
            if box.boxclass != "image" or not box.image_data:
                continue
            if cap_hit:
                box.role = "drop"
                box.drop_reason = "image-size-cap"
                continue
            h = images.content_hash(box.image_data)
            ext = (box.image_ext or "png").lower()
            if h not in path_by_hash:
                if total_bytes + len(box.image_data) > MAX_TOTAL_IMAGE_BYTES:
                    warnings.warn(
                        f"document images exceed the {MAX_TOTAL_IMAGE_BYTES // (1024 * 1024)}"
                        " MB per-document cap -- remaining images will not be embedded",
                        stacklevel=2,
                    )
                    cap_hit = True
                    box.role = "drop"
                    box.drop_reason = "image-size-cap"
                    continue
                total_bytes += len(box.image_data)
                path_by_hash[h] = f"images/{h}.{ext}"
                if assets_path is not None:
                    assets_path.mkdir(parents=True, exist_ok=True)
                    out_file = assets_path / f"{h}.{ext}"
                    if not out_file.exists():
                        # Never half of one: the next run would take it for whole.
                        part = out_file.with_suffix(".tmp")
                        part.write_bytes(box.image_data)
                        part.replace(out_file)
            box.image_path = path_by_hash[h]


_MAX_HEADING_TITLE_CHARS = 120


def _looks_like_title(text: str) -> bool:
    """Conservative filter for "does this heading-box text look like a real
    document title" -- used only as a fallback when the PDF carries no
    ``/Title`` metadata (e.g. samples/paper.pdf). Rejects empty/overlong
    text and (nearly) all-caps garbage (a common layout-model artifact: a running
    header or decorative banner misclassified as title/section-header)."""
    text = text.strip()
    if not text or len(text) > _MAX_HEADING_TITLE_CHARS:
        return False
    capitals = sum(c.isupper() for c in text)
    small = sum(c.islower() for c in text)
    # One misread small letter ("JOEL GREENBLATT v ANDREW TOBIAS") is no
    # reason to keep it.
    return capitals == 0 or capitals / (capitals + small) <= 0.85


def _first_heading_title(raw: RawDocument, word_counts: Mapping[str, int] | None = None) -> str:
    """The first ``title``/``section-header`` box in document reading order
    that looks like a plausible title, cleaned the same way body text is.
    Used by ``_guess_title`` when PDF metadata carries no title at all
    (e.g. samples/paper.pdf, whose title is only its first heading box on
    page 0). In a PDF only the first page counts: a later heading is as
    likely the publisher or a line of authors, and the file name says more."""
    is_pdf = (raw.metadata or {}).get("format") != "epub"
    for page in raw.pages[:1] if is_pdf else raw.pages:
        for box in page.boxes:
            if box.role == "drop":
                continue
            if box.boxclass not in ("title", "section-header"):
                continue
            text = clean.clean_box_text([l.text for l in box.lines], word_counts)
            if _looks_like_title(text):
                return text
    return ""


def _guess_title(
    raw: RawDocument, fallback_title: str = "", word_counts: Mapping[str, int] | None = None
) -> str:
    """Prefer PDF `/Title` metadata, then a plausible first heading box.
    When neither exists, fall back to ``fallback_title`` (empty string by
    default) -- callers that have a meaningful name for this document (the
    CLI's own pdf path, the API's original upload filename stem) should
    pass it via ``PipelineOptions.fallback_title``. Must NOT derive a
    fallback from ``pdf_path`` itself: the API always runs this on the
    stored copy `data/docs/<id>/source.pdf`, so that stem is always
    literally "source" -- see CLAUDE.md's title-bug writeup."""
    meta_title = (raw.metadata or {}).get("title") or ""
    meta_title = meta_title.strip()
    if meta_title:
        return meta_title
    if not (raw.metadata or {}).get("title_from_headings", True):
        return fallback_title.strip()
    heading_title = _first_heading_title(raw, word_counts)
    if heading_title:
        return heading_title
    return fallback_title.strip()


def _build_draft_blocks(
    raw: RawDocument, opts: PipelineOptions, word_counts: Mapping[str, int] | None = None
) -> list[DraftBlock]:
    drafts: list[DraftBlock] = []
    for page in raw.pages:
        for bi, box in enumerate(page.boxes):
            if box.role == "drop":
                continue
            if box.boxclass == "image":
                # No text at all (never chunked/spoken -- see
                # types.BoxKind's "image" docstring): skip the
                # clean/text-emptiness handling every other kind below
                # goes through, since an image box is legitimately
                # text-empty. `box.image_path` is only set once
                # `_finalize_images` has run (before this is called, in
                # `run()` below).
                drafts.append(
                    DraftBlock(
                        kind="image",
                        page=page.page_number,
                        skippable=True,
                        text="",
                        box_ref=(page.page_number, bi),
                        image_path=box.image_path,
                        alt=box.alt,
                        img_width=box.img_width,
                        img_height=box.img_height,
                    )
                )
                continue
            if box.boxclass == "code":
                text = box.raw_text  # as it is: its line breaks and spaces matter
            else:
                text = clean.clean_box_text([l.text for l in box.lines], word_counts)
            if not text.strip():
                continue
            skippable = box.role == "skippable"
            drafts.append(
                DraftBlock(
                    kind=box.boxclass,
                    page=page.page_number,
                    skippable=skippable,
                    text=text,
                    box_ref=(page.page_number, bi),
                    emphasis=clean.move_ranges(box.lines[0].text, text, box.emphasis) if box.emphasis else [],
                    box_refs=[(page.page_number, bi)],
                )
            )
    return drafts


def _stitch_cross_page(
    drafts: list[DraftBlock], is_epub: bool = False, word_counts: Mapping[str, int] | None = None
) -> list[DraftBlock]:
    """Join a mid-sentence paragraph split across a page break (see
    clean.should_stitch). For EPUB, each "page" is a separate spine
    document (a whole XHTML file, e.g. a chapter) -- a paragraph never
    legitimately continues from the end of one spine document into the
    start of the next, so this is a no-op for ``is_epub=True`` regardless
    of what clean.should_stitch would say about the boundary text (which
    could false-positive, e.g. a chapter deliberately ending on a
    lowercase abbreviation)."""
    if is_epub:
        return drafts
    result: list[DraftBlock] = []
    i = 0
    while i < len(drafts):
        cur = drafts[i]
        last_page = cur.page  # a stitched paragraph spans several pages
        while (
            i + 1 < len(drafts)
            and cur.kind == "text"
            and not cur.skippable
            and drafts[i + 1].kind == "text"
            and not drafts[i + 1].skippable
            and drafts[i + 1].page == last_page + 1
            and clean.should_stitch(cur.text, drafts[i + 1].text)
        ):
            nxt = drafts[i + 1]
            cur = DraftBlock(
                kind="text",
                page=cur.page,
                skippable=False,
                text=clean.stitch(cur.text, nxt.text, word_counts),
                box_ref=cur.box_ref,
                box_refs=cur.box_refs + nxt.box_refs,
            )
            last_page = nxt.page
            i += 1
        result.append(cur)
        i += 1
    return result


def _assign_chapters(drafts: list[DraftBlock], seeds: list[ChapterSeed]) -> None:
    seed_idx = 0
    current = -1
    for db in drafts:
        while seed_idx < len(seeds):
            seed = seeds[seed_idx]
            if seed.box_ref is not None:
                # "At or past" in document order, not equality: a seed
                # whose box was stitched into a neighbour, or that
                # resolved behind an earlier seed's box, must not stall
                # here forever -- every later block would inherit
                # `current` and the rest of the book would collapse into
                # one chapter.
                triggered = db.box_ref >= seed.box_ref
            else:
                triggered = db.page >= seed.start_page
            if triggered:
                current = seed_idx
                seed_idx += 1
            else:
                break
        db.chapter_index = current


def detect_languages(
    chapters: list[Chapter], blocks: list[Block], opts: PipelineOptions, metadata_language: str | None
) -> str | None:
    """Sets each chapter's `language` from its own spoken text and returns
    the document's: the file's metadata tag when it has a usable one (and
    the text isn't plainly in another language), else
    the language with the most text across the chapters (a bilingual book
    is labelled by its main language, not by whichever comes first), else
    a guess over the whole text (every chapter too short to tell)."""
    spoken: dict[str, list[str]] = {}
    for block in blocks:
        if not _should_skip_chunks(block.kind, opts):
            spoken.setdefault(block.chapter_id, []).append(block.text)

    size_by_language: dict[str, int] = {}
    for ch in chapters:
        text = "\n\n".join(spoken.get(ch.id, []))
        ch.language = detect_language(text) if text else None
        if ch.language:
            # Weighted by characters, not words: Japanese/Chinese have no
            # spaces, so a word count would make their chapters weigh nothing.
            size_by_language[ch.language] = size_by_language.get(ch.language, 0) + len(text)

    language = normalize_language_tag(metadata_language) if metadata_language else None
    main, size = max(size_by_language.items(), key=lambda kv: kv[1], default=(None, 0))
    if language:
        total = sum(len(t) for parts in spoken.values() for t in parts)
        own = language.split("-")[0]
        # A bilingual book keeps its label: some of it is in that language.
        wrong = main is not None and own not in size_by_language and size > 0.6 * total and label_is_wrong(language, main)
        return main if wrong else language
    if main:
        return main
    all_text = "\n\n".join(t for parts in spoken.values() for t in parts)
    return detect_language(all_text) if all_text else None


def _should_skip_chunks(kind: str, opts: PipelineOptions) -> bool:
    if kind in ("image", "code"):
        return True  # never gated by a skip_* toggle -- always silent
    # "credit" is chunked like a caption: whether it is spoken is the user's
    # GLOBAL skip_credits app setting, applied at playback/synthesis time.
    if kind == "caption":
        return opts.skip_captions
    if kind == "footnote":
        return opts.skip_footnotes
    if kind == "metadata":
        return opts.skip_front_matter
    if kind == "table":
        return opts.skip_tables
    if kind == "reference":
        return opts.skip_references
    return False


def _early_block_count(blocks: list[Block], start_block_id: str | None) -> int:
    """How many blocks the early part has; 0 = the book is too short for one."""
    start = next((b.char_start for b in blocks if b.id == start_block_id), 0)
    total = blocks[-1].char_end if blocks else 0
    for i, block in enumerate(blocks[1:], 1):
        size = block.char_start - start
        chapter_ends = block.chapter_id != blocks[i - 1].chapter_id
        if (size >= _EARLY_MIN_CHARS and chapter_ends) or size >= _EARLY_MAX_CHARS:
            return i if total - block.char_start >= _EARLY_MIN_REST_CHARS else 0
    return 0


def _early_text(full: DocumentText, n: int) -> DocumentText:
    """`full` with only its first `n` blocks and the chapters they are in."""
    blocks = full.blocks[:n]
    kept = {b.id for b in blocks}
    chapters = []
    for ch in full.chapters:
        ids = [i for i in ch.block_ids if i in kept]
        if ids:
            chapters.append(ch.model_copy(update={"block_ids": ids}))
    return full.model_copy(update={"blocks": blocks, "chapters": chapters})


def _build_chunks(
    blocks: list[Block],
    document_text: DocumentText,
    document_text_str: str,
    opts: PipelineOptions,
    report: ProgressCallback | None = None,
) -> list[Chunk]:
    chunks: list[Chunk] = []
    # Each chunk is normalized for its chapter's language (a bilingual book's
    # chapters differ), else the book's; a language the user set goes for all.
    chapter_language = {ch.id: ch.language for ch in document_text.chapters}
    for i, block in enumerate(blocks):
        if not _should_skip_chunks(block.kind, opts):
            language = opts.language or chapter_language.get(block.chapter_id) or document_text.language
            chunks.extend(chunk_block(document_text_str, block, opts, language))
        if report:
            report("chunk", i + 1, len(blocks))

    # renumber globally + fix very first chunk's gap
    for idx, c in enumerate(chunks):
        c.index = idx
        c.id = f"chunk-{idx:05d}"
    if chunks:
        chunks[0].gap_before_ms = 0
    return chunks


def run(
    source_path: str | Path,
    opts: PipelineOptions | None = None,
    progress_cb: ProgressCallback | None = None,
    extract_log_path: str | Path | None = None,
    assets_dir: str | Path | None = None,
    early_cb: EarlyCallback | None = None,
    positions_path: str | Path | None = None,
) -> tuple[DocumentText, list[Chunk]]:
    """Dispatches on ``source_path``'s suffix: ``.pdf`` -> the pypdfium2 +
    heuristics extraction path (``extract.extract_document``), ``.epub`` and the other
    reflowable formats (``ebook.EBOOK_SUFFIXES``) -> ``epub.extract_epub`` (same
    ``RawDocument`` shape, so every stage below runs unchanged). Any other
    suffix is a hard error (``ValueError``) -- a closed set rather than a
    "try to sniff the format" fallback, so callers get a clear failure for
    anything textpipe doesn't actually support yet.

    ``assets_dir``, when given, is where embedded-image bytes get written
    (as ``<assets_dir>/<content-hash>.<ext>``, see ``_finalize_images``) --
    every resulting ``Block.image_path`` is relative to it (e.g.
    ``"images/ab12cd34ef56.jpg"``), and is set the same way whether or not
    ``assets_dir`` is given (callers that only want the detected image
    metadata, e.g. tests, can pass ``None`` and skip disk I/O entirely).

    ``early_cb``, when given, is called at most once, with the start of a
    long book as soon as that is ready (see ``EarlyText``).

    ``positions_path``, when given, is where a PDF's sentence positions are
    written (see ``positions.py``). Nothing is written for an e-book.
    """
    opts = opts or PipelineOptions()
    suffix = Path(source_path).suffix.lower()

    def report(stage: str, current: int, total: int) -> None:
        if progress_cb:
            progress_cb(stage, current, total)

    report("extract", 0, 1)
    if suffix == ".pdf":
        raw = extract_document(
            source_path,
            use_ocr=(opts.ocr != "off"),
            force_ocr=(opts.ocr == "force"),
            ocr_language=ocr_language.installed_model(opts.language) if opts.language else None,
        )
    elif is_ebook(source_path):
        raw = extract_epub(source_path)
    else:
        raise ValueError(f"unsupported input format: {suffix}")
    report("extract", 1, 1)

    is_epub = is_ebook(source_path)  # reflowable: no OCR, no page breaks

    report("ocr", 0, 1)
    scanned_pages: list[int] = []
    if not is_epub:
        scanned_pages = ocr.run_ocr_if_needed(source_path, raw, opts)
    report("ocr", 1, 1)

    layout.classify(raw)
    _finalize_images(raw, Path(assets_dir) if assets_dir is not None else None)

    if extract_log_path is not None:
        _write_extract_log(raw, extract_log_path, scanned_pages)

    seeds = structure.detect_chapters(raw)
    word_counts = clean.count_words(
        line.text for page in raw.pages for box in page.boxes if box.role != "drop" for line in box.lines
    )
    title = _guess_title(raw, opts.fallback_title, word_counts)
    if not seeds:
        seeds = [ChapterSeed(title=title, level=1, start_page=0, box_ref=None)]

    drafts = _build_draft_blocks(raw, opts, word_counts)
    drafts = _stitch_cross_page(drafts, is_epub=is_epub, word_counts=word_counts)
    _assign_chapters(drafts, seeds)

    has_front_matter = any(d.chapter_index == -1 for d in drafts)
    chapters: list[Chapter] = []
    chapter_id_by_index: dict[int, str] = {}
    if has_front_matter:
        ch = Chapter(id="ch-front", index=0, title="Front matter", level=1, start_page=0, block_ids=[])
        chapters.append(ch)
        chapter_id_by_index[-1] = ch.id
    for si, seed in enumerate(seeds):
        ch = Chapter(
            id=f"ch-{si}",
            index=len(chapters),
            title=seed.title,
            level=seed.level,
            start_page=seed.start_page,
            block_ids=[],
        )
        chapters.append(ch)
        chapter_id_by_index[si] = ch.id

    chapter_by_id = {ch.id: ch for ch in chapters}

    report("structure", 1, 1)

    blocks: list[Block] = []
    doc_text_parts: list[str] = []
    pos = 0
    n_drafts = len(drafts)
    for i, db in enumerate(drafts):
        chapter_id = chapter_id_by_index[db.chapter_index]
        block_id = f"b{i}"
        text = db.text
        char_start = pos
        char_end = pos + len(text)
        block = Block(
            id=block_id,
            chapter_id=chapter_id,
            kind=db.kind,  # pyright: ignore[reportArgumentType] -- pydantic checks it
            page=db.page,
            skippable=db.skippable,
            text=text,
            char_start=char_start,
            char_end=char_end,
            sentences=[],
            image_path=db.image_path,
            alt=db.alt,
            width=db.img_width,
            height=db.img_height,
            emphasis=[Emphasis(start=s, end=e, style=style) for s, e, style in db.emphasis],  # pyright: ignore[reportArgumentType] -- pydantic checks it
        )
        blocks.append(block)
        doc_text_parts.append(text)
        pos = char_end + 2  # "\n\n" separator
        chapter_by_id[chapter_id].block_ids.append(block_id)

    document_text_str = "\n\n".join(doc_text_parts)

    detected_language = detect_languages(chapters, blocks, opts, (raw.metadata or {}).get("language"))

    document_text = DocumentText(
        title=title,
        page_count=raw.page_count,
        chapters=chapters,
        blocks=blocks,
        language=detected_language,
    )

    def find_sentences(start: int, end: int, background: bool = False) -> None:
        spans_per_block = sentences.split_many(
            ["" if b.kind == "code" else b.text for b in blocks[start:end]], background
        )
        for i, spans in enumerate(spans_per_block, start):
            block = blocks[i]
            parts = [
                (s0 + p0, s0 + p1, n > 0)
                for s0, s1 in spans
                for n, (p0, p1) in enumerate(split_parts(block.text[s0:s1]))
            ]
            block.sentences = [
                Sentence(
                    id=f"{block.id}:s{k}",
                    block_id=block.id,
                    char_start=block.char_start + s0,
                    char_end=block.char_start + s1,
                    continues=continues,
                )
                for k, (s0, s1, continues) in enumerate(parts)
            ]
            report("blocks", i + 1, n_drafts)

    n_early, body_start = 0, None
    if early_cb is not None:
        body_start = find_body_start(document_text, Path(source_path))
        n_early = _early_block_count(blocks, body_start.block_id if body_start else None)
    if early_cb is not None and n_early:
        find_sentences(0, n_early)
        early = _early_text(document_text, n_early)
        early_chunks = _build_chunks(early.blocks, document_text, document_text_str, opts)
        if early_chunks:
            early_cb(EarlyText(early, early_chunks, sum(count_words(b.text) for b in blocks), body_start))
    find_sentences(n_early, n_drafts, background=n_early > 0)

    if positions_path is not None and not is_epub:
        refs = [d.box_refs for d in drafts]
        positions.write(positions.locate(raw, blocks, refs, word_counts), positions_path)

    chunks = _build_chunks(blocks, document_text, document_text_str, opts, report)
    return document_text, chunks


def _write_extract_log(raw: RawDocument, path: str | Path, scanned_pages: list[int]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    lines.append(f"page_count={raw.page_count} scanned_pages={scanned_pages} ocr_language={raw.ocr_language}")
    for page in raw.pages:
        lines.append(f"--- page {page.page_number} ({page.width}x{page.height}) ---")
        if page.ocr_error:
            lines.append(f"  OCR failed: {page.ocr_error}")
        for bi, box in enumerate(page.boxes):
            preview = box.raw_text.replace("\n", " ")[:100]
            lines.append(
                f"  [{bi}] class={box.boxclass} role={box.role} bbox={box.bbox} "
                f"fontsize={box.max_fontsize} text={preview!r}"
            )
    path.write_text("\n".join(lines), encoding="utf-8")


def write(document_text: DocumentText, chunks: list[Chunk], outdir: str | Path) -> None:
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "text.json").write_text(document_text.model_dump_json(indent=2), encoding="utf-8")
    chunks_payload = [c.model_dump() for c in chunks]
    (outdir / "chunks.json").write_text(json.dumps(chunks_payload, indent=2), encoding="utf-8")
