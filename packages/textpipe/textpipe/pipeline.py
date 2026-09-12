"""Top-level orchestration: PDF -> (DocumentText, list[Chunk]).

Stages, in order: extract -> OCR (if needed) -> layout classification ->
chapter detection -> draft block assembly (clean text + cross-page
stitching) -> chapter assignment -> Block/Sentence construction -> chunking.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import clean, layout, ocr, sentences, structure
from .chunk import chunk_block
from .extract import Box, RawDocument, extract_document
from .types import Block, Chapter, Chunk, DocumentText, PipelineOptions, Sentence
from .structure import ChapterSeed

ProgressCallback = Callable[[str, int, int], None]


@dataclass
class DraftBlock:
    kind: str
    page: int
    skippable: bool
    text: str
    box_ref: tuple[int, int]
    chapter_index: int = -1


def _guess_title(raw: RawDocument, pdf_path: str | Path) -> str:
    meta_title = (raw.metadata or {}).get("title") or ""
    meta_title = meta_title.strip()
    if meta_title:
        return meta_title
    return Path(pdf_path).stem


def _build_draft_blocks(raw: RawDocument, opts: PipelineOptions) -> list[DraftBlock]:
    drafts: list[DraftBlock] = []
    for page in raw.pages:
        for bi, box in enumerate(page.boxes):
            if box.role == "drop":
                continue
            text = clean.clean_box_text([l.text for l in box.lines])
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
                )
            )
    return drafts


def _stitch_cross_page(drafts: list[DraftBlock]) -> list[DraftBlock]:
    result: list[DraftBlock] = []
    i = 0
    while i < len(drafts):
        cur = drafts[i]
        while (
            i + 1 < len(drafts)
            and cur.kind == "text"
            and not cur.skippable
            and drafts[i + 1].kind == "text"
            and not drafts[i + 1].skippable
            and drafts[i + 1].page == cur.page + 1
            and clean.should_stitch(cur.text, drafts[i + 1].text)
        ):
            nxt = drafts[i + 1]
            cur = DraftBlock(
                kind="text",
                page=cur.page,
                skippable=False,
                text=clean.stitch(cur.text, nxt.text),
                box_ref=cur.box_ref,
            )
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
                triggered = db.box_ref == seed.box_ref
            else:
                triggered = db.page >= seed.start_page
            if triggered:
                current = seed_idx
                seed_idx += 1
            else:
                break
        db.chapter_index = current


def _should_skip_chunks(kind: str, opts: PipelineOptions) -> bool:
    if kind == "caption":
        return opts.skip_captions
    if kind == "footnote":
        return opts.skip_footnotes
    if kind == "table":
        return opts.skip_tables
    return False


def run(
    pdf_path: str | Path,
    opts: PipelineOptions | None = None,
    progress_cb: ProgressCallback | None = None,
    extract_log_path: str | Path | None = None,
) -> tuple[DocumentText, list[Chunk]]:
    opts = opts or PipelineOptions()

    def report(stage: str, current: int, total: int) -> None:
        if progress_cb:
            progress_cb(stage, current, total)

    report("extract", 0, 1)
    raw = extract_document(
        pdf_path,
        use_ocr=(opts.ocr != "off"),
        force_ocr=(opts.ocr == "force"),
    )
    report("extract", 1, 1)

    report("ocr", 0, 1)
    scanned_pages = ocr.run_ocr_if_needed(pdf_path, raw, opts)
    report("ocr", 1, 1)

    layout.classify(raw)

    if extract_log_path is not None:
        _write_extract_log(raw, extract_log_path, scanned_pages)

    seeds = structure.detect_chapters(raw)
    title = _guess_title(raw, pdf_path)
    if not seeds:
        seeds = [ChapterSeed(title=title, level=1, start_page=0, box_ref=None)]

    drafts = _build_draft_blocks(raw, opts)
    drafts = _stitch_cross_page(drafts)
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
            kind=db.kind,  # type: ignore[arg-type]
            page=db.page,
            skippable=db.skippable,
            text=text,
            char_start=char_start,
            char_end=char_end,
            sentences=[],
        )
        for k, (s0, s1) in enumerate(sentences.split_sentences(text)):
            block.sentences.append(
                Sentence(
                    id=f"{block_id}:s{k}",
                    block_id=block_id,
                    char_start=char_start + s0,
                    char_end=char_start + s1,
                )
            )
        blocks.append(block)
        doc_text_parts.append(text)
        pos = char_end + 2  # "\n\n" separator
        for ch in chapters:
            if ch.id == chapter_id:
                ch.block_ids.append(block_id)
        report("blocks", i + 1, n_drafts)

    document_text_str = "\n\n".join(doc_text_parts)

    document_text = DocumentText(
        title=title,
        page_count=raw.page_count,
        chapters=chapters,
        blocks=blocks,
    )

    chunks: list[Chunk] = []
    n_blocks = len(blocks)
    for i, block in enumerate(blocks):
        if _should_skip_chunks(block.kind, opts):
            report("chunk", i + 1, n_blocks)
            continue
        block_chunks = chunk_block(document_text_str, block, opts)
        chunks.extend(block_chunks)
        report("chunk", i + 1, n_blocks)

    # renumber globally + fix very first chunk's gap
    for idx, c in enumerate(chunks):
        c.index = idx
        c.id = f"chunk-{idx:05d}"
    if chunks:
        chunks[0].gap_before_ms = 0

    return document_text, chunks


def _write_extract_log(raw: RawDocument, path: str | Path, scanned_pages: list[int]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    lines.append(f"page_count={raw.page_count} scanned_pages={scanned_pages}")
    for page in raw.pages:
        lines.append(f"--- page {page.page_number} ({page.width}x{page.height}) ---")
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
