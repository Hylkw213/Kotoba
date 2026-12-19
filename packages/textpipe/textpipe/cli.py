"""``python -m textpipe <pdf-or-epub> --out <dir> [options]``"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import pipeline
from .types import PipelineOptions


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="textpipe", description="PDF/EPUB/MOBI -> clean text -> chunks")
    p.add_argument("pdf", type=str, help="Path to the input PDF, EPUB or MOBI")
    p.add_argument("--out", type=str, required=True, help="Output directory for text.json/chunks.json/extract.log")
    p.add_argument("--skip-captions", action="store_true")
    p.add_argument("--skip-footnotes", action="store_true")
    p.add_argument("--skip-tables", action="store_true")
    p.add_argument("--skip-references", action="store_true")
    p.add_argument("--ocr", choices=["auto", "force", "off"], default="auto")
    p.add_argument("--max-chunk-chars", type=int, default=300)
    p.add_argument("--min-chunk-chars", type=int, default=60)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    opts = PipelineOptions(
        skip_captions=args.skip_captions,
        skip_footnotes=args.skip_footnotes,
        skip_tables=args.skip_tables,
        skip_references=args.skip_references,
        ocr=args.ocr,
        max_chunk_chars=args.max_chunk_chars,
        min_chunk_chars=args.min_chunk_chars,
        # Unlike the API (which runs on a stored `source.pdf` copy and must
        # NOT use that path's stem -- see PipelineOptions.fallback_title's
        # docstring), the CLI's own pdf argument IS the real file, so its
        # stem is a reasonable last-resort title.
        fallback_title=Path(args.pdf).stem,
    )

    start = time.perf_counter()

    def progress(stage: str, current: int, total: int) -> None:
        if total > 1:
            print(f"[{stage}] {current}/{total}", file=sys.stderr, end="\r")
        else:
            print(f"[{stage}]", file=sys.stderr)

    outdir = Path(args.out)
    document_text, chunks = pipeline.run(
        args.pdf,
        opts,
        progress_cb=progress,
        extract_log_path=outdir / "extract.log",
        assets_dir=outdir / "images",
        positions_path=outdir / "positions.json",
    )
    pipeline.write(document_text, chunks, outdir)

    elapsed = time.perf_counter() - start

    scanned_pages: list[int] = []
    log_path = outdir / "extract.log"
    if log_path.exists():
        first_line = log_path.read_text(encoding="utf-8").splitlines()[0]
        marker = "scanned_pages="
        if marker in first_line:
            try:
                scanned_pages = eval(first_line.split(marker, 1)[1], {"__builtins__": {}})
            except Exception:
                scanned_pages = []

    print()
    print(f"pages:      {document_text.page_count}")
    print(f"chapters:   {len(document_text.chapters)}")
    print(f"blocks:     {len(document_text.blocks)}")
    print(f"chunks:     {len(chunks)}")
    print(f"scanned pages (auto-detected): {len(scanned_pages)} {scanned_pages if scanned_pages else ''}")
    print(f"time:       {elapsed:.2f}s")
    print(f"output:     {outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
