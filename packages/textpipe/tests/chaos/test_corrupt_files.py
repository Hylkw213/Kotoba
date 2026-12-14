"""Chaos level 1 (textpipe): damaged PDFs and EPUBs through
`pipeline.run`, each in its own subprocess with a time and memory limit,
because what we are looking for includes hangs, runaway memory and hard
crashes (pdfium is C++), not only exceptions.

Expected for every damaged file: a usable result, or a Python exception
the api can turn into a message. Not acceptable: a hang, a crash by
signal (it takes the api's extraction worker down with it), or eating all
memory. `CHAOS_SEED` / `CHAOS_FILES` pick the mutations.
"""

from __future__ import annotations

import io
import os
import random
import signal
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.chaos

SAMPLES = Path(__file__).resolve().parents[4] / "samples"
BASE_SEED = int(os.environ.get("CHAOS_SEED", "1"))
N_FILES = int(os.environ.get("CHAOS_FILES", "24"))
TIME_LIMIT_S = 180
# Peak RSS allowed. One extraction worker already holds ~1.2 GB (the ONNX
# sentence splitter) and the api runs four. Measured, not enforced with
# RLIMIT_AS: ONNX reserves far more address space than it touches, and a
# cap makes it abort.
PEAK_RSS_LIMIT_MB = 4096

_RUNNER = r"""
import resource, sys
from textpipe import pipeline
try:
    doc, chunks = pipeline.run(sys.argv[1])
    print("RESULT ok", len(chunks))
except Exception as exc:
    print("RESULT exception", type(exc).__module__ + "." + type(exc).__name__, str(exc)[:200].replace("\n", " "))
print("PEAK_MB", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024)
"""


def _mutate_bytes(data: bytes, rng: random.Random) -> tuple[bytes, str]:
    kind = rng.choice(["truncate", "flip", "zero_range", "dup_range", "drop_tail_xref"])
    b = bytearray(data)
    if kind == "truncate":
        cut = rng.randrange(1, len(b))
        return bytes(b[:cut]), f"truncate@{cut}"
    if kind == "flip":
        n = rng.randint(1, 64)
        for _ in range(n):
            i = rng.randrange(len(b))
            b[i] = rng.randrange(256)
        return bytes(b), f"flip x{n}"
    if kind == "zero_range":
        i = rng.randrange(len(b))
        n = rng.randint(1, 4096)
        b[i : i + n] = bytes(min(n, len(b) - i))
        return bytes(b), f"zero {i}+{n}"
    if kind == "dup_range":
        i = rng.randrange(len(b))
        n = rng.randint(1, 8192)
        return bytes(b[: i + n] + b[i : i + n] + b[i + n :]), f"dup {i}+{n}"
    # PDFs: lose the trailer/xref so pdfium has to rebuild it.
    k = data.rfind(b"xref")
    return (data[:k] if k > 0 else data[: len(data) // 2]), "drop_tail_xref"


def _mutate_epub(data: bytes, rng: random.Random) -> tuple[bytes, str]:
    src = zipfile.ZipFile(io.BytesIO(data))
    names = src.namelist()
    kind = rng.choice(["drop_member", "garble_xml", "empty_member", "huge_text", "deep_nesting", "bytes"])
    if kind == "bytes":
        return _mutate_bytes(data, rng)
    target = rng.choice([n for n in names if n != "mimetype"] or names)
    if kind in ("huge_text", "deep_nesting"):
        target = rng.choice([n for n in names if n.endswith((".xhtml", ".html", ".htm"))] or names)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in names:
            body = src.read(name)
            if name == target:
                if kind == "drop_member":
                    continue
                if kind == "garble_xml":
                    cut = rng.randrange(1, max(2, len(body)))
                    body = body[:cut] + b"<<&&</broken" + body[cut:]
                elif kind == "empty_member":
                    body = b""
                elif kind == "huge_text":
                    # one 100 KB paragraph with no sentence punctuation
                    words = b"the quick brown fox jumps over the lazy dog "
                    para = b"<p>" + words * (100_000 // len(words)) + b"</p>"
                    body = body.replace(b"</body>", para + b"</body>", 1)
                elif kind == "deep_nesting":
                    depth = 50_000
                    body = body.replace(b"</body>", b"<div>" * depth + b"x" + b"</div>" * depth + b"</body>", 1)
            dst.writestr(name, body)
    return out.getvalue(), f"{kind}:{target}"


def _cases():
    sources = sorted(p for p in SAMPLES.iterdir() if p.suffix in (".pdf", ".epub") and p.name != "book.pdf")
    rng = random.Random(BASE_SEED)
    return [(i, rng.choice(sources)) for i in range(N_FILES)]


@pytest.mark.parametrize("case", _cases(), ids=lambda c: f"{c[0]}-{c[1].name}")
def test_damaged_file_fails_cleanly(case, tmp_path):
    i, source = case
    rng = random.Random(f"{BASE_SEED}:{i}")
    data = source.read_bytes()
    mutated, how = (_mutate_epub if source.suffix == ".epub" else _mutate_bytes)(data, rng)
    path = tmp_path / f"damaged{source.suffix}"
    path.write_bytes(mutated)
    # keep the reproducer around for the report
    keep = Path(os.environ.get("CHAOS_KEEP_DIR", tmp_path))
    keep.mkdir(parents=True, exist_ok=True)
    (keep / f"{BASE_SEED}-{i}-{source.stem}{source.suffix}").write_bytes(mutated)

    try:
        proc = subprocess.run(
            [sys.executable, "-c", _RUNNER, str(path)],
            capture_output=True, text=True, timeout=TIME_LIMIT_S,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"{source.name} [{how}]: still running after {TIME_LIMIT_S}s")
    result = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT")]
    if proc.returncode < 0:
        pytest.fail(f"{source.name} [{how}]: killed by {signal.Signals(-proc.returncode).name}\n{proc.stderr[-2000:]}")
    assert result, f"{source.name} [{how}]: exit {proc.returncode}, no result\n{proc.stderr[-2000:]}"
    line = result[-1]
    print(f"{source.name} [{how}]: {line}")
    for bad in ("MemoryError", "RecursionError"):
        assert bad not in line, f"{source.name} [{how}]: {line}"
    peak = [int(ln.split()[1]) for ln in proc.stdout.splitlines() if ln.startswith("PEAK_MB")]
    assert peak and peak[0] < PEAK_RSS_LIMIT_MB, f"{source.name} [{how}]: peak RSS {peak} MB"
