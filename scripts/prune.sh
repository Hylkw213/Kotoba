#!/usr/bin/env bash
# Reclaim disk space under ./data by removing things no longer referenced by
# the DB. Safe by default: prints what it WOULD delete (with sizes) and
# deletes nothing unless --yes is passed.
#
# Usage: scripts/prune.sh [--yes] [--export-days N] [--data-dir DIR]
#   --dry-run        (default) report only, delete nothing
#   --yes            actually delete what the dry-run would report
#   --export-days N  delete data/docs/<id>/exports/* files older than N days
#                     (default 30)
#   --data-dir DIR   data dir to operate on (default: ./data next to this repo)
#
# What this looks at (see apps/api/app/schema.sql for the authoritative
# schema, and the plan's "Storage" section for the on-disk layout):
#
#   (a) data/docs/<id>/ directories whose doc id no longer has a row in
#       `documents` (orphaned by a delete that didn't finish, a crash, etc).
#   (b) data/docs/<id>/audio/<engine>/<voice>/<speed>/ dirs that are stale:
#         - an (engine, voice) combo that is neither the doc's current
#           (engine_id, voice_id) setting nor referenced by any `ready` OR
#           `degraded` row in `chunk_audio` (a degraded chunk still has a
#           real served file — see scheduler.py/audio_store.py) -> the
#           whole combo (every speed) is removed.
#         - otherwise, for a kept combo, any speed subdir other than "1.0"
#           (the base file every other speed is derived from via ffmpeg
#           atempo — see `audio_store.py::derive_speed_variant`), that
#           combo's OWN speeds referenced by its `ready`/`degraded`
#           chunk_audio rows, and — only when this is the doc's current
#           (engine, voice) setting — the doc's current `speed`, is
#           removed.
#   (c) *.opus/*.json sidecar pairs whose sidecar `text_hash` no longer
#       matches the current `chunks.json` (stale after re-extraction).
#   (d) data/docs/<id>/exports/* files older than --export-days.
#
# Dependency-light like the other scripts/*.sh: the actual pruning logic is
# a small inline Python script (stdlib only: sqlite3, json, pathlib) run via
# `uv run --python 3.12 -`, so no project venv is needed to run this.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

DRY_RUN=1
EXPORT_DAYS=30
DATA_DIR="$REPO_ROOT/data"

usage() {
    sed -n '2,25p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
    case "$1" in
        --yes) DRY_RUN=0; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --export-days)
            EXPORT_DAYS="$2"; shift 2 ;;
        --export-days=*)
            EXPORT_DAYS="${1#*=}"; shift ;;
        --data-dir)
            DATA_DIR="$2"; shift 2 ;;
        --data-dir=*)
            DATA_DIR="${1#*=}"; shift ;;
        -h|--help)
            usage; exit 0 ;;
        *)
            echo "unknown argument: $1" >&2
            usage >&2
            exit 1 ;;
    esac
done

DB_PATH="$DATA_DIR/app.sqlite"
if [ ! -f "$DB_PATH" ]; then
    echo "no DB at $DB_PATH — nothing to prune" >&2
    exit 0
fi

if [ "$DRY_RUN" -eq 1 ]; then
    echo "==> DRY RUN (default) — nothing will be deleted. Pass --yes to actually delete." >&2
else
    echo "==> --yes given — deleting for real." >&2
fi

uv run --python 3.12 - "$DATA_DIR" "$DB_PATH" "$EXPORT_DAYS" "$DRY_RUN" <<'PYEOF'
"""Prune stale doc/audio/export data under DATA_DIR. See scripts/prune.sh's
header comment for exactly what each rule does and why. stdlib only."""
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

data_dir = Path(sys.argv[1])
db_path = Path(sys.argv[2])
export_days = float(sys.argv[3])
dry_run = sys.argv[4] == "1"

docs_dir = data_dir / "docs"


def speed_key(speed: float) -> str:
    # Mirrors apps/api/app/services/audio_store.py::speed_key exactly —
    # directory names on disk are produced by that function.
    return f"{round(speed, 1):.1f}"


def dir_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def human(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f}{unit}" if unit != "B" else f"{int(size)}B"
        size /= 1024
    return f"{size:.1f}TB"


con = sqlite3.connect(str(db_path))
con.row_factory = sqlite3.Row

documents = {
    row["id"]: row
    for row in con.execute("SELECT id, engine_id, voice_id, speed FROM documents")
}

# Referenced (engine, voice) -> {speed_key, ...} per doc, from chunk_audio
# rows whose status is 'ready' OR 'degraded' — a degraded chunk still has a
# real served file on disk (see audio_store.write()/scheduler.py), so it is
# just as "referenced" as a ready one and must never be treated as
# unreferenced/orphaned.
ready_speeds: dict[str, dict[tuple[str, str], set[str]]] = {}
for row in con.execute(
    "SELECT DISTINCT doc_id, engine_id, voice_id, speed FROM chunk_audio "
    "WHERE status IN ('ready', 'degraded')"
):
    combo_map = ready_speeds.setdefault(row["doc_id"], {})
    combo_map.setdefault((row["engine_id"], row["voice_id"]), set()).add(speed_key(row["speed"]))

con.close()

# Each candidate: (kind, [paths], size_bytes, reason)
candidates: list[tuple[str, list[Path], int, str]] = []
removed_dirs: list[Path] = []  # whole directories already slated for rmtree


def under_removed_dir(p: Path) -> bool:
    return any(d == p or d in p.parents for d in removed_dirs)


if not docs_dir.exists():
    print(f"no docs dir at {docs_dir} — nothing to prune")
    sys.exit(0)

for doc_path in sorted(p for p in docs_dir.iterdir() if p.is_dir()):
    doc_id = doc_path.name
    doc = documents.get(doc_id)

    if doc is None:
        size = dir_size(doc_path)
        candidates.append(
            ("orphan_doc", [doc_path], size,
             f"orphan: no `documents` row for doc id {doc_id!r}")
        )
        removed_dirs.append(doc_path)
        continue

    cur_engine = doc["engine_id"]
    cur_voice = doc["voice_id"]
    cur_speed_key = speed_key(doc["speed"])
    doc_ready_speeds = ready_speeds.get(doc_id, {})

    # -- (b) stale audio: whole (engine, voice) combos, then speed variants
    audio_dir = doc_path / "audio"
    if audio_dir.is_dir():
        for engine_dir in sorted(p for p in audio_dir.iterdir() if p.is_dir()):
            engine_id = engine_dir.name
            for voice_dir in sorted(p for p in engine_dir.iterdir() if p.is_dir()):
                voice_id = voice_dir.name
                is_current = engine_id == cur_engine and voice_id == cur_voice
                referenced_speeds = doc_ready_speeds.get((engine_id, voice_id), set())
                is_ready = bool(referenced_speeds)

                if not is_current and not is_ready:
                    size = dir_size(voice_dir)
                    candidates.append(
                        ("stale_voice", [voice_dir], size,
                         f"{doc_id}: ({engine_id}, {voice_id}) is not the doc's "
                         f"current setting ({cur_engine}, {cur_voice}) and has no "
                         "`ready`/`degraded` row in `chunk_audio`")
                    )
                    removed_dirs.append(voice_dir)
                    continue

                # Keep-speeds for THIS combo: whatever speeds this combo's
                # own chunk_audio rows actually target, plus the "1.0" base
                # every derived speed is generated from, plus — only for
                # the doc's current (engine, voice) — the doc's current
                # speed setting (covers a speed the user just switched to,
                # before any chunk has finished synthesizing at it yet).
                keep_speeds = set(referenced_speeds) | {"1.0"}
                if is_current:
                    keep_speeds.add(cur_speed_key)

                for speed_dir in sorted(p for p in voice_dir.iterdir() if p.is_dir()):
                    if speed_dir.name in keep_speeds:
                        continue
                    size = dir_size(speed_dir)
                    candidates.append(
                        ("stale_speed", [speed_dir], size,
                         f"{doc_id}: {engine_id}/{voice_id}/{speed_dir.name} is "
                         f"not the 1.0 base, not referenced by a `ready`/"
                         f"`degraded` chunk_audio row for this (engine, voice), "
                         f"and not the doc's current speed for its current "
                         f"setting ({cur_speed_key})")
                    )
                    removed_dirs.append(speed_dir)

    # -- (c) stale sidecars: text_hash no longer matches chunks.json
    chunks_path = doc_path / "chunks.json"
    if chunks_path.exists() and audio_dir.is_dir():
        try:
            chunks = json.loads(chunks_path.read_text(encoding="utf-8"))
            hashmap = {c["id"]: c["text_hash"] for c in chunks}
        except (json.JSONDecodeError, KeyError, TypeError):
            hashmap = None

        if hashmap is not None:
            for jf in sorted(audio_dir.rglob("*.json")):
                if under_removed_dir(jf):
                    continue  # already counted as part of a whole dir above
                try:
                    sidecar = json.loads(jf.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    continue
                chunk_id = sidecar.get("chunk_id")
                current_hash = hashmap.get(chunk_id)
                if current_hash is not None and sidecar.get("text_hash") == current_hash:
                    continue
                opus = jf.with_suffix(".opus")
                paths = [jf] + ([opus] if opus.exists() else [])
                size = sum(f.stat().st_size for f in paths)
                why = (
                    f"chunk {chunk_id!r} no longer exists in chunks.json"
                    if current_hash is None
                    else f"text_hash mismatch for {chunk_id!r} (doc re-extracted)"
                )
                candidates.append(("stale_sidecar", paths, size, f"{doc_id}: {why}"))

    # -- (d) old exports
    exports_dir = doc_path / "exports"
    if exports_dir.is_dir():
        cutoff = time.time() - export_days * 86400
        for f in sorted(p for p in exports_dir.iterdir() if p.is_file()):
            age_days = (time.time() - f.stat().st_mtime) / 86400
            if f.stat().st_mtime < cutoff:
                candidates.append(
                    ("old_export", [f], f.stat().st_size,
                     f"{doc_id}: export is {age_days:.1f} days old (> {export_days:g})")
                )

if not candidates:
    print("nothing to prune.")
    sys.exit(0)

by_kind: dict[str, int] = {}
total = 0
failed_by_kind: dict[str, int] = {}
failed_total = 0
failed_items: list[tuple[str, Path, str]] = []  # (kind, path, error_msg)

for kind, paths, size, reason in candidates:
    rel_paths = ", ".join(str(p.relative_to(data_dir)) for p in paths)
    action = "would delete" if dry_run else "deleting"
    print(f"[{kind}] {action} {rel_paths} ({human(size)}) — {reason}")
    by_kind[kind] = by_kind.get(kind, 0) + size
    total += size

    if not dry_run:
        for p in paths:
            try:
                if p.is_dir():
                    shutil.rmtree(p)
                else:
                    p.unlink()
            except OSError as e:
                print(f"[FAILED] {p.relative_to(data_dir)}: {e.strerror}", file=sys.stderr)
                failed_by_kind[kind] = failed_by_kind.get(kind, 0) + size
                failed_total += size
                failed_items.append((kind, p, e.strerror))

if not dry_run:
    # Clean up now-empty directories left behind under audio/ and exports/.
    for doc_path in sorted(p for p in docs_dir.iterdir() if p.is_dir()):
        audio_dir = doc_path / "audio"
        if not audio_dir.is_dir():
            continue
        for engine_dir in list(audio_dir.iterdir()):
            if not engine_dir.is_dir():
                continue
            for voice_dir in list(engine_dir.iterdir()):
                if voice_dir.is_dir() and not any(voice_dir.iterdir()):
                    try:
                        voice_dir.rmdir()
                    except OSError as e:
                        # Don't count cleanup failures separately — if a subdir
                        # couldn't be deleted, it's already tracked as failed.
                        pass
            if engine_dir.is_dir() and not any(engine_dir.iterdir()):
                try:
                    engine_dir.rmdir()
                except OSError:
                    pass

print()
print("-- summary by category --")
for kind, size in sorted(by_kind.items()):
    reclaimed = size - failed_by_kind.get(kind, 0)
    print(f"  {kind}: {human(reclaimed)}")
verb = "would reclaim" if dry_run else "reclaimed"
reclaimed_total = total - failed_total
print(f"total {verb}: {human(reclaimed_total)} ({reclaimed_total} bytes) across {len(candidates) - len(failed_items)} item(s)")

if failed_items:
    print()
    print("-- deletion failures --", file=sys.stderr)
    for kind, path, error in failed_items:
        print(f"  [{kind}] {path.relative_to(data_dir)}: {error}", file=sys.stderr)
    print(f"Failed to delete {len(failed_items)} item(s) ({human(failed_total)})", file=sys.stderr)
    print("data written by the containers is root-owned — run `sudo just prune --yes` "
          "or `docker compose exec api sh -c 'rm -rf /data/docs/<id>'`", file=sys.stderr)
    sys.exit(2)

if dry_run:
    print()
    print("Re-run with --yes to actually delete.")
    sys.exit(0)
sys.exit(0)
PYEOF
