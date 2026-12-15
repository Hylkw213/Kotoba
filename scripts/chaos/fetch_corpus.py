"""Download a corpus of real public-domain books for the textpipe corpus run
(`scripts/chaos/corpus_run.py`, docs/chaos-testing-plan.md).

Sources, picked with a seeded RNG so a corpus can be rebuilt:
- Project Gutenberg EPUB3s in several languages (catalog: pg_catalog.csv),
- scanned books (PDF with an OCR text layer) from the Internet Archive,
- arXiv papers (multi-column layouts, math, references).

Polite on purpose: one request at a time, a pause between requests, a
generic user agent, files under a size cap, and nothing downloaded twice
(a rerun only fetches what's missing). Writes `manifest.json` next to the
files: source URL, language and title for each.

    uv run --python 3.12 scripts/chaos/fetch_corpus.py [--dir ~/.cache/kotoba-corpus] [--seed 1]

Stdlib only. The files are untrusted input: they are only ever parsed by
textpipe inside a subprocess (corpus_run.py), never executed.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

UA = "kotoba-test-corpus/1.0 (public-domain test corpus; low rate)"
PAUSE_S = 2.0
MAX_BYTES = 25 * 1024 * 1024

GUTENBERG_LANGS = {"en": 90, "nl": 12, "de": 12, "fr": 12, "es": 8, "it": 6, "fi": 6, "pt": 5, "sv": 4,
                   "zh": 4, "ja": 3, "ru": 4, "la": 3, "eo": 3}


def get(url: str, limit: int = MAX_BYTES) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"over {limit} bytes")
    return data


def gutenberg(rng: random.Random) -> list[dict]:
    raw = get("https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv", 64 * 1024 * 1024).decode("utf-8")
    rows = [r for r in csv.DictReader(io.StringIO(raw)) if r.get("Type") == "Text"]
    picks = []
    for lang, n in GUTENBERG_LANGS.items():
        pool = [r for r in rows if r.get("Language", "").split(";")[0].strip() == lang]
        for r in rng.sample(pool, min(n, len(pool))):
            gid = r["Text#"]
            picks.append({
                "name": f"pg{gid}.epub", "source": "gutenberg", "language": lang, "title": r.get("Title", "")[:120],
                "url": f"https://www.gutenberg.org/cache/epub/{gid}/pg{gid}-images-3.epub",
            })
    return picks


def internet_archive(rng: random.Random, n: int = 25) -> list[dict]:
    q = urllib.parse.urlencode({
        "q": "mediatype:texts AND collection:(americana OR toronto OR cdl) AND date:[1700-01-01 TO 1925-12-31]",
        "fl[]": "identifier", "rows": "400", "page": "1", "output": "json",
    })
    ids = [d["identifier"] for d in json.loads(get(f"https://archive.org/advancedsearch.php?{q}"))["response"]["docs"]]
    picks = []
    for ident in rng.sample(ids, len(ids)):
        if len(picks) >= n:
            break
        time.sleep(PAUSE_S)
        try:
            meta = json.loads(get(f"https://archive.org/metadata/{ident}", 8 * 1024 * 1024))
        except Exception as exc:  # noqa: BLE001 - skip items whose metadata won't load
            print(f"  skipping {ident}: {exc}", flush=True)
            continue
        pdfs = [f for f in meta.get("files", []) if f.get("name", "").endswith(".pdf")
                and f.get("size") and int(f["size"]) < 15 * 1024 * 1024]
        if not pdfs:
            continue
        f = pdfs[0]
        lang = (meta.get("metadata", {}).get("language") or "")
        picks.append({
            "name": f"ia-{ident}.pdf", "source": "internet_archive", "language": str(lang)[:20],
            "title": str(meta.get("metadata", {}).get("title", ""))[:120],
            "url": f"https://archive.org/download/{ident}/{urllib.parse.quote(f['name'])}",
        })
    return picks


def arxiv(rng: random.Random, n: int = 15) -> list[dict]:
    cats = ["cs.CL", "math.CO", "physics.hist-ph", "q-bio.PE", "econ.GN", "astro-ph.EP"]
    picks = []
    for cat in cats:
        time.sleep(3.0)
        feed = get(f"https://export.arxiv.org/api/query?search_query=cat:{cat}&start={rng.randint(0, 200)}&max_results=6")
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for e in ET.fromstring(feed).findall("a:entry", ns)[: max(1, n // len(cats))]:
            aid = e.find("a:id", ns).text.rsplit("/", 1)[-1]
            picks.append({
                "name": f"arxiv-{aid.replace('/', '_')}.pdf", "source": "arxiv", "language": "en",
                "title": " ".join((e.find("a:title", ns).text or "").split())[:120],
                "url": f"https://arxiv.org/pdf/{aid}",
            })
    return picks


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(Path.home() / ".cache" / "kotoba-corpus"))
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    out = Path(args.dir).expanduser()
    files = out / "files"
    files.mkdir(parents=True, exist_ok=True)
    manifest_path = out / "manifest.json"
    rng = random.Random(args.seed)

    if manifest_path.exists():
        entries = json.loads(manifest_path.read_text())
    else:
        entries = []
        for name, fn in (("gutenberg", gutenberg), ("internet archive", internet_archive), ("arxiv", arxiv)):
            print(f"listing {name} ...", flush=True)
            try:
                entries += fn(rng)
            except Exception as exc:  # noqa: BLE001 - one source down shouldn't stop the rest
                print(f"  {name} listing failed: {exc}", flush=True)
        manifest_path.write_text(json.dumps(entries, indent=1, ensure_ascii=False))

    ok = failed = 0
    for i, e in enumerate(entries):
        path = files / e["name"]
        if path.exists():
            ok += 1
            continue
        time.sleep(PAUSE_S)
        try:
            data = get(e["url"])
            path.write_bytes(data)
            ok += 1
            print(f"[{i + 1}/{len(entries)}] {e['name']} {len(data) // 1024} KB", flush=True)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            e["fetch_error"] = str(exc)[:200]
            print(f"[{i + 1}/{len(entries)}] {e['name']} failed: {exc}", flush=True)
    manifest_path.write_text(json.dumps(entries, indent=1, ensure_ascii=False))
    print(f"done: {ok} files, {failed} failed, in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
