"""Run textpipe over a corpus of real books and flag what looks wrong
(docs/chaos-testing-plan.md, "real-world input").

Every file runs through `pipeline.run` in its own subprocess, with a time
limit, its peak memory measured, and these checks on the result:

  hard (a user would hit it):
    crash            an exception other than a clean "can't read this file"
    timeout / oom    over the time limit, or over the memory budget
    over_engine      a chunk whose normalized text is over the engines'
                     300-character max_chars (the engine would 400 on it)
    empty_chunk      a chunk with no normalized text at all
    span             a chunk or sentence whose offsets don't select its own text
    midword          a chunk with a space inside a word (a sentence cut mid-word)
    coverage         a sentence in no chunk or in two (playback would skip or
                     repeat it)
  soft (worth a look, may be fine):
    no_text          a book that produced no chunks
    no_chapters / one_chapter_long_book / long_chapter_title
    repeated_block   the same short block 5+ times (a running header or
                     footer that would be read aloud on every page)
    page_number      blocks that are only a number
    replacement_char U+FFFD in the text (a decoding failure)
    mojibake         UTF-8 read as Latin-1 ("Ã©")
    control_chars    C0 control characters in the text
    language         detected language differs from the catalog's
    slow             over 60 s

    cd packages/textpipe && uv run python ../../scripts/chaos/corpus_run.py \\
        [--corpus ~/.cache/kotoba-corpus] [--jobs 4] [--only pg1234]

Writes results.jsonl and a summary to a new /tmp/kotoba-corpus-* folder.
The files are untrusted input: they are parsed by textpipe only, in a
subprocess, never executed.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import queue
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ENGINE_MAX_CHARS = 300
TIME_LIMIT_S = 600
MEMORY_BUDGET_MB = 4096
SLOW_S = 60

CHILD = r"""
import json, re, resource, sys, time
from collections import Counter

t0 = time.monotonic()
out = {"ok": False, "issues": []}
def issue(kind, detail=""):
    out["issues"].append([kind, str(detail)[:300]])

try:
    from textpipe import pipeline
    doc, chunks = pipeline.run(sys.argv[1])
    out["ok"] = True
except Exception as exc:
    out["error"] = f"{type(exc).__module__}.{type(exc).__name__}: {exc}"[:400]
    doc, chunks = None, []
out["elapsed_s"] = round(time.monotonic() - t0, 2)

if doc is not None:
    blocks = {b.id: b for b in doc.blocks}
    text = "\n".join(b.text for b in doc.blocks)
    out.update(pages=doc.page_count, chapters=len(doc.chapters), blocks=len(doc.blocks),
               chunks=len(chunks), chars=len(text), language=doc.language)
    if not chunks:
        issue("no_text")
    if not doc.chapters:
        issue("no_chapters")
    elif len(doc.chapters) == 1 and len(text) > 60000:
        issue("one_chapter_long_book", f"{len(text)} chars")
    for ch in doc.chapters:
        if len(ch.title) > 200:
            issue("long_chapter_title", ch.title[:120])

    # chunks: size, emptiness, spans
    longest = max((len(c.normalized_text) for c in chunks), default=0)
    out["longest_chunk"] = longest
    over = [c for c in chunks if len(c.normalized_text) > __MAX__]
    if over:
        issue("over_engine", f"{len(over)} chunk(s), longest {longest}: {over[0].normalized_text[:120]!r}")
    # no letter or digit at all (a `* * *` scene break) is fine: the api
    # makes those a short silence (audio_store.has_speakable_text)
    empty = [c for c in chunks if not c.normalized_text.strip() and any(ch.isalnum() for ch in c.text)]
    if empty:
        issue("empty_chunk", f"{len(empty)} chunk(s), e.g. text={empty[0].text[:80]!r}")
    # A chunk is its pieces joined with a space (chunk.py), so it may have a
    # space the source doesn't (CJK sentences, a long sentence's pieces).
    # That's fine between words; a space between two letters is a word cut
    # in two (F-12), which the engine reads as two words.
    def spaced(ch):  # a letter of a script that puts spaces between words (not CJK)
        return ch.isalpha() and ord(ch) < 0x2E80

    def squash(t):
        return "".join(t.split())

    bad_span = midword = 0
    midword_example = ""
    for c in chunks:
        b = blocks.get(c.block_id)
        got = b.text[c.char_start - b.char_start:c.char_end - b.char_start] if b else None
        if got == c.text:
            continue
        if got is None or squash(got) != squash(c.text):
            bad_span += 1
            continue
        gi = 0
        for ci, ch in enumerate(c.text):
            if gi < len(got) and got[gi] == ch:
                gi += 1
            elif ch.isspace() and 0 < ci < len(c.text) - 1 and spaced(c.text[ci - 1]) and spaced(c.text[ci + 1]) \
                    and not (gi < len(got) and got[gi].isspace()):
                midword += 1
                midword_example = midword_example or c.text[max(0, ci - 25):ci + 25]
                break
            elif got[gi:gi + 1].isspace():
                gi += 1
    if midword:
        issue("midword", f"{midword} chunk(s) with a word cut in two, e.g. {midword_example!r}")
    for b in doc.blocks:
        for s in b.sentences:
            if not (b.char_start <= s.char_start <= s.char_end <= b.char_end):
                bad_span += 1
    if bad_span:
        issue("span", f"{bad_span} chunk/sentence span(s) don't select their text")

    # every speakable sentence in exactly one chunk
    # (a sentence too long for one chunk is split over neighbouring chunks:
    # that's by design; anything else is a sentence read twice)
    in_chunks = Counter(i for c in chunks for i in c.sentence_ids)
    where = {}
    for c in chunks:
        for i in c.sentence_ids:
            where.setdefault(i, []).append(c.index)
    sentences = [s.id for b in doc.blocks for s in b.sentences]
    from textpipe.normalize import normalize
    length = {s.id: len(normalize(b.text[s.char_start - b.char_start:s.char_end - b.char_start]).text)
              for b in doc.blocks for s in b.sentences}
    missing = [i for i in sentences if in_chunks[i] == 0]
    twice = [i for i, idx in where.items() if len(idx) > 1 and (
        idx != list(range(idx[0], idx[0] + len(idx))) or length.get(i, 0) <= __MAX__)]
    unknown = set(in_chunks) - set(sentences)
    if missing or twice or unknown:
        issue("coverage", f"{len(missing)} in no chunk, {len(twice)} in two, {len(unknown)} unknown ids; "
                          f"e.g. {(missing + twice + sorted(unknown))[:3]}")

    # text quality
    spoken = [b for b in doc.blocks if not b.skippable and b.text.strip()]
    reps = Counter(b.text.strip() for b in spoken if len(b.text.strip()) < 80)
    rep = [(t, n) for t, n in reps.most_common(3) if n >= 5 and not re.fullmatch(r"[\W_]*", t)]
    if rep:
        issue("repeated_block", "; ".join(f"{t[:50]!r} x{n}" for t, n in rep))
    nums = sum(1 for b in spoken if re.fullmatch(r"\s*[\[(]?\d{1,4}[\])]?\s*", b.text))
    if nums >= 3:
        issue("page_number", f"{nums} number-only blocks")
    spoken_text = "\n".join(b.text for b in spoken)
    if "�" in spoken_text:
        issue("replacement_char", spoken_text.count("�"))
    if re.search(r"Ã[\x80-\xbf©¨§ ¼¶]|â€[™œ\x9d”“]", spoken_text):
        issue("mojibake", re.search(r".{0,20}(?:Ã[\x80-\xbf©¨§ ¼¶]|â€[™œ\x9d”“]).{0,20}", spoken_text).group(0))
    ctrl = re.findall(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", spoken_text)
    if ctrl:
        issue("control_chars", f"{len(ctrl)} ({sorted(set(map(hex, map(ord, ctrl))))[:5]})")

out["peak_mb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
print("RESULT " + json.dumps(out))
""".replace("__MAX__", str(ENGINE_MAX_CHARS))

HARD = {"crash", "timeout", "oom", "over_engine", "empty_chunk", "span", "coverage", "midword"}

# Clean "this file can't be read" errors: the api shows them as a failed import.
CLEAN_ERRORS = ("EpubError", "PdfError", "PdfiumError", "UnsupportedFormat", "DRM", "encrypted")


# Each child gets its own slice of the CPUs: the sentence splitter
# (onnxruntime) otherwise starts a thread per core in every child, and a few
# children at once run 10x slower than one alone.
_slots: queue.Queue[list[int]] = queue.Queue()


def run_one(path: Path, entry: dict) -> dict:
    cpus = _slots.get()
    try:
        return _run_one(path, entry, cpus)
    finally:
        _slots.put(cpus)


def _run_one(path: Path, entry: dict, cpus: list[int]) -> dict:
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "OMP_NUM_THREADS": str(len(cpus))}
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", CHILD, str(path)],
            capture_output=True, text=True, timeout=TIME_LIMIT_S, env=env, cwd=tempfile.gettempdir(), check=False,
            preexec_fn=lambda: os.sched_setaffinity(0, cpus),
        )
    except subprocess.TimeoutExpired:
        return {**entry, "ok": False, "issues": [["timeout", f"over {TIME_LIMIT_S}s"]]}
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), None)
    if line is None:
        tail = (proc.stderr or "").strip().splitlines()[-3:]
        return {**entry, "ok": False, "elapsed_s": round(time.monotonic() - t0, 1),
                "issues": [["crash", f"exit {proc.returncode}: {' | '.join(tail)[:300]}"]]}
    r = {**entry, **json.loads(line[len("RESULT "):])}
    if not r["ok"] and not any(k in r.get("error", "") for k in CLEAN_ERRORS):
        r["issues"].append(["crash", r["error"]])
    if r.get("peak_mb", 0) > MEMORY_BUDGET_MB:
        r["issues"].append(["oom", f"peak {r['peak_mb']} MB"])
    if r.get("elapsed_s", 0) > SLOW_S:
        r["issues"].append(["slow", f"{r['elapsed_s']} s"])
    lang, want = r.get("language"), (entry.get("language") or "")[:2]
    if r["ok"] and entry.get("source") == "gutenberg" and lang and want and not lang.startswith(want):
        r["issues"].append(["language", f"detected {lang}, catalog says {want}"])
    return r


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=str(Path.home() / ".cache" / "kotoba-corpus"))
    ap.add_argument("--jobs", type=int, default=4, help="books at once; the CPUs are split between them")
    ap.add_argument("--only", help="substring of file names to run")
    ap.add_argument("--resume", help="a results folder from an earlier run: skip its finished books, add to it")
    args = ap.parse_args()
    corpus = Path(args.corpus).expanduser()
    manifest = json.loads((corpus / "manifest.json").read_text())
    entries = [e for e in manifest if (corpus / "files" / e["name"]).exists()
               and (not args.only or args.only in e["name"])]
    allowed = sorted(os.sched_getaffinity(0))
    args.jobs = max(1, min(args.jobs, len(allowed)))
    for j in range(args.jobs):
        _slots.put(allowed[j::args.jobs])
    results = []
    if args.resume:
        out = Path(args.resume)
        results = [json.loads(ln) for ln in (out / "results.jsonl").read_text().splitlines() if ln.strip()]
        done = {r["name"] for r in results}
        entries = [e for e in entries if e["name"] not in done]
    else:
        out = Path(tempfile.mkdtemp(prefix="kotoba-corpus-"))
    print(f"{len(entries)} files to run, results in {out}", flush=True)

    with cf.ThreadPoolExecutor(args.jobs) as pool, (out / "results.jsonl").open("a") as f:
        futs = {pool.submit(run_one, corpus / "files" / e["name"], e): e for e in entries}
        for i, fut in enumerate(cf.as_completed(futs), 1):
            r = fut.result()
            results.append(r)
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            kinds = sorted({k for k, _ in r["issues"]})
            print(f"[{i}/{len(entries)}] {r['name']}: {'ok' if r['ok'] else 'FAILED'} "
                  f"{r.get('elapsed_s', '?')}s {r.get('chunks', '?')} chunks {kinds or ''}", flush=True)

    kinds = Counter(k for r in results for k in {k for k, _ in r["issues"]})
    print("\n== issues (files) ==")
    for k, n in kinds.most_common():
        print(f"  {'HARD' if k in HARD else 'soft'} {k:24} {n}")
    print("\n== hard issues ==")
    for r in results:
        for k, d in r["issues"]:
            if k in HARD:
                print(f"  {r['name']} [{r.get('source')}/{r.get('language')}] {k}: {d}")
    ok = [r for r in results if r["ok"]]
    if ok:
        t = sorted(r["elapsed_s"] for r in ok)
        m = sorted(r.get("peak_mb", 0) for r in ok)
        print(f"\nimported {len(ok)}/{len(results)}; time median {t[len(t) // 2]}s max {t[-1]}s; "
              f"peak memory median {m[len(m) // 2]} MB max {m[-1]} MB")
    (out / "summary.json").write_text(json.dumps({"issues": kinds}, indent=1))
    return 1 if any(k in HARD for k in kinds) else 0


if __name__ == "__main__":
    sys.exit(main())
