"""Run ``find_body_start`` over a directory of ``doc-*/`` folders (each with
``text.json`` and optionally ``source.epub``) and print, per book, the first
chapters (with word counts), which are skipped, and the chosen start.

    cd packages/textpipe && uv run --python 3.12 python scripts/eval_body_start.py <docs-dir> [-n 10] [-q] [--filter substr]
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from textpipe.body_start import find_body_start  # noqa: E402
from textpipe.types import DocumentText  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("docs_dir", type=Path)
    ap.add_argument("-n", type=int, default=10, help="chapters to list per book")
    ap.add_argument("-q", action="store_true", help="only the summary table")
    ap.add_argument("--filter", default="", help="only books whose title contains this")
    ap.add_argument("--no-epub", action="store_true", help="ignore source.epub (title/content signals only)")
    args = ap.parse_args()

    rows: list[tuple[str, str, str]] = []
    worst = 0.0
    for d in sorted(args.docs_dir.glob("doc-*")):
        tj = d / "text.json"
        if not tj.exists():
            continue
        text = DocumentText.model_validate_json(tj.read_text())
        if args.filter and args.filter.lower() not in text.title.lower():
            continue
        src = d / "source.epub"
        t0 = time.perf_counter()
        bs = find_body_start(text, None if args.no_epub or not src.exists() else src)
        worst = max(worst, time.perf_counter() - t0)
        words = {c.id: sum(len(b.text.split()) for b in text.blocks if b.chapter_id == c.id and b.kind != "image") for c in text.chapters}
        skipped = set(bs.skipped_chapter_ids) if bs else set()
        by_id = {c.id: c for c in text.chapters}
        if not args.q:
            print(f"## {text.title}  [{d.name}]  ({len(text.chapters)} chapters)")
            for c in text.chapters[: args.n]:
                mark = "SKIP " if c.id in skipped else ("START" if bs and c.id == bs.chapter_id else "     ")
                print(f"   {mark} {c.title[:60]!r:64} {words[c.id]:>6}w")
        start_title = by_id[bs.chapter_id].title if bs else "(none: start of book)"
        reason = bs.reason if bs else "-"
        n_skip = len(skipped)
        if not args.q:
            print(f"   => start: {start_title!r}  skipped={n_skip}  reason: {reason}\n")
        rows.append((text.title.split(":")[0][:42], f"{start_title[:50]} [{bs.block_id if bs else '-'}] (skip {n_skip})", reason))

    print("\n=== summary ===")
    for t, s, r in rows:
        print(f"{t:44} -> {s:66} | {r}")
    print(f"\n{len(rows)} books, slowest call {worst * 1000:.0f} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
