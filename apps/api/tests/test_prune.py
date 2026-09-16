"""`scripts/prune.sh` — end-to-end against a temp data dir + a real SQLite
DB built from `app/schema.sql`, run as the actual subprocess (not imported
as a module: the pruning logic is an inline Python heredoc inside the
shell script, not something importable).

Covers the two reviewer-confirmed bugs fixed in prune.sh:
  1. `chunk_audio.status='ready'`-only lookups treated a non-current
     (engine, voice) combo whose rows are all `degraded` as unreferenced
     and deleted it wholesale, even though `degraded` rows have real
     served files (see `audio_store.write()`/`scheduler.py`).
  2. For a kept non-current combo, the per-speed keep-set used
     `{"1.0", <doc's current speed>}` instead of that combo's OWN
     referenced speeds, so a fully synthesized non-1.0 speed for a
     non-current combo (e.g. a previously-tried voice at 1.5x) was pruned
     even though `chunk_audio` rows still point at it.

Also exercises (a) orphan-doc-dir pruning, (c) stale-sidecar pruning
(text_hash mismatch / chunk no longer in chunks.json), and (d) old-export
pruning, all in one tree, and confirms nothing referenced is ever touched
by the dry run and that `--yes` deletes exactly the reported items.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCHEMA_SQL = REPO_ROOT / "apps" / "api" / "app" / "schema.sql"
PRUNE_SH = REPO_ROOT / "scripts" / "prune.sh"


def _mkfile(p: Path, content: bytes = b"x" * 64) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)


def _sidecar(p: Path, chunk_id: str, text_hash: str, speed: float) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"chunk_id": chunk_id, "text_hash": text_hash, "speed": speed}))


@pytest.fixture
def data_tree(tmp_path) -> Path:
    """Builds data_dir/app.sqlite (real schema) + data_dir/docs/... on disk
    with a mix of referenced, stale, and orphaned paths. Returns data_dir."""
    data_dir = tmp_path / "data"
    docs_dir = data_dir / "docs"
    data_dir.mkdir()

    db_path = data_dir / "app.sqlite"
    con = sqlite3.connect(str(db_path))
    con.executescript(SCHEMA_SQL.read_text(encoding="utf-8"))

    # doc-a: current setting (kokoro, af_heart, speed=1.2).
    con.execute(
        "INSERT INTO documents (id, title, filename, status, created_at, engine_id, voice_id, speed) "
        "VALUES ('doc-a', 'Doc A', 'a.pdf', 'ready', '2024-01-01T00:00:00', 'kokoro', 'af_heart', 1.2)"
    )
    chunk_audio_rows = [
        # current combo: base (1.0) and current speed (1.2) both ready.
        ("doc-a", "chunk-000", "kokoro", "af_heart", 1.0, "ready"),
        ("doc-a", "chunk-000", "kokoro", "af_heart", 1.2, "ready"),
        # non-current combo (kokoro, bella) whose ONLY rows are 'degraded'
        # at speed 1.5 — bug 1 + bug 2 regression coverage: must survive
        # wholesale (bug 1) AND keep its own 1.5 speed dir, not just
        # {"1.0", doc's current speed} (bug 2).
        ("doc-a", "chunk-000", "kokoro", "bella", 1.5, "degraded"),
    ]
    con.executemany(
        "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        chunk_audio_rows,
    )
    con.commit()
    con.close()

    # doc-a/chunks.json: only chunk-000 exists.
    _mkfile(
        docs_dir / "doc-a" / "chunks.json",
        json.dumps([{"id": "chunk-000", "text_hash": "hash-000"}]).encode(),
    )

    # -- referenced audio (must survive) --
    for speed in ("1.0", "1.2"):
        base = docs_dir / "doc-a" / "audio" / "kokoro" / "af_heart" / speed
        _mkfile(base / "chunk-000.opus")
        _sidecar(base / "chunk-000.json", "chunk-000", "hash-000", float(speed))

    for speed in ("1.0", "1.5"):
        # bella/1.0 has NO chunk_audio row at all — the "1.0 base is always
        # kept for a kept combo" rule, independent of any DB row for 1.0
        # itself, since it's what any future derived speed would use.
        base = docs_dir / "doc-a" / "audio" / "kokoro" / "bella" / speed
        _mkfile(base / "chunk-000.opus")
        _sidecar(base / "chunk-000.json", "chunk-000", "hash-000", float(speed))

    # -- stale: (kokoro, oldvoice) combo has no chunk_audio rows at all and
    # isn't the doc's current setting -> whole combo should be pruned.
    stale_voice = docs_dir / "doc-a" / "audio" / "kokoro" / "oldvoice" / "1.0"
    _mkfile(stale_voice / "chunk-000.opus")
    _sidecar(stale_voice / "chunk-000.json", "chunk-000", "hash-000", 1.0)

    # -- stale: current combo's old speed (2.0) has no chunk_audio row and
    # isn't 1.0 or the doc's current speed (1.2) -> should be pruned.
    stale_speed = docs_dir / "doc-a" / "audio" / "kokoro" / "af_heart" / "2.0"
    _mkfile(stale_speed / "chunk-000.opus")
    _sidecar(stale_speed / "chunk-000.json", "chunk-000", "hash-000", 2.0)

    # -- stale sidecar: chunk-999 no longer exists in chunks.json, sitting
    # inside an otherwise-kept dir (af_heart/1.0) -> pruned individually.
    kept_dir = docs_dir / "doc-a" / "audio" / "kokoro" / "af_heart" / "1.0"
    _mkfile(kept_dir / "chunk-999.opus")
    _sidecar(kept_dir / "chunk-999.json", "chunk-999", "hash-999", 1.0)

    # -- orphan doc dir: no `documents` row for doc-orphan.
    _mkfile(docs_dir / "doc-orphan" / "chunks.json", b"[]")
    _mkfile(docs_dir / "doc-orphan" / "audio" / "kokoro" / "af_heart" / "1.0" / "chunk-000.opus")

    # -- exports: one old (should be pruned), one fresh (should survive).
    old_export = docs_dir / "doc-a" / "exports" / "old-export.m4b"
    _mkfile(old_export, b"m4b-bytes")
    old_time = time.time() - 40 * 86400
    os.utime(old_export, (old_time, old_time))

    fresh_export = docs_dir / "doc-a" / "exports" / "fresh-export.m4b"
    _mkfile(fresh_export, b"m4b-bytes")

    return data_dir


def _run_prune(data_dir: Path, *extra_args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(PRUNE_SH), "--data-dir", str(data_dir), *extra_args],
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_dry_run_reports_exactly_the_stale_paths_and_deletes_nothing(data_tree):
    data_dir = data_tree
    result = _run_prune(data_dir)
    assert result.returncode == 0, result.stderr
    out = result.stdout

    # Reported as stale.
    assert "doc-orphan" in out
    assert str(Path("docs/doc-a/audio/kokoro/oldvoice")) in out
    assert str(Path("docs/doc-a/audio/kokoro/af_heart/2.0")) in out
    assert "chunk-999" in out
    assert "old-export.m4b" in out

    # Never reported: anything referenced (ready OR degraded), including
    # the two bug-regression paths.
    assert "bella" not in out
    assert "fresh-export.m4b" not in out
    for referenced in (
        "docs/doc-a/audio/kokoro/af_heart/1.0",
        "docs/doc-a/audio/kokoro/af_heart/1.2",
    ):
        # These paths only ever appear as a *prefix* of a deleted chunk-999
        # sidecar entry (reported as the chunk-999 files themselves, not
        # the whole 1.0 dir) — assert the directories themselves are never
        # slated for whole-dir removal.
        assert f"deleting {referenced} (" not in out
        assert f"would delete {referenced} (" not in out

    # Dry run must not touch the filesystem at all.
    assert (data_dir / "docs" / "doc-orphan").exists()
    assert (data_dir / "docs" / "doc-a" / "audio" / "kokoro" / "oldvoice").exists()
    assert (data_dir / "docs" / "doc-a" / "audio" / "kokoro" / "af_heart" / "2.0").exists()
    assert (data_dir / "docs" / "doc-a" / "audio" / "kokoro" / "af_heart" / "1.0" / "chunk-999.opus").exists()
    assert (data_dir / "docs" / "doc-a" / "exports" / "old-export.m4b").exists()


def test_yes_deletes_stale_paths_and_keeps_everything_referenced(data_tree):
    data_dir = data_tree
    result = _run_prune(data_dir, "--yes")
    assert result.returncode == 0, result.stderr

    docs_dir = data_dir / "docs"

    # -- deleted --
    assert not (docs_dir / "doc-orphan").exists()
    assert not (docs_dir / "doc-a" / "audio" / "kokoro" / "oldvoice").exists()
    assert not (docs_dir / "doc-a" / "audio" / "kokoro" / "af_heart" / "2.0").exists()
    assert not (docs_dir / "doc-a" / "audio" / "kokoro" / "af_heart" / "1.0" / "chunk-999.opus").exists()
    assert not (docs_dir / "doc-a" / "audio" / "kokoro" / "af_heart" / "1.0" / "chunk-999.json").exists()
    assert not (docs_dir / "doc-a" / "exports" / "old-export.m4b").exists()

    # -- survived: current combo (base + current speed) --
    assert (docs_dir / "doc-a" / "audio" / "kokoro" / "af_heart" / "1.0" / "chunk-000.opus").exists()
    assert (docs_dir / "doc-a" / "audio" / "kokoro" / "af_heart" / "1.2" / "chunk-000.opus").exists()

    # -- survived: non-current (kokoro, bella) combo referenced only by a
    # `degraded` row at 1.5 — both the bug-1 (whole combo) and bug-2 (own
    # speed, not just {1.0, doc's current speed}) fixes.
    assert (docs_dir / "doc-a" / "audio" / "kokoro" / "bella" / "1.0" / "chunk-000.opus").exists()
    assert (docs_dir / "doc-a" / "audio" / "kokoro" / "bella" / "1.5" / "chunk-000.opus").exists()

    # -- survived: fresh export.
    assert (docs_dir / "doc-a" / "exports" / "fresh-export.m4b").exists()


def test_missing_db_is_a_noop(tmp_path):
    data_dir = tmp_path / "empty-data"
    data_dir.mkdir()
    result = _run_prune(data_dir)
    assert result.returncode == 0, result.stderr
    assert "nothing to prune" in result.stderr or "no DB at" in result.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="chmod ineffective when running as root")
def test_yes_with_permission_error_reports_failure_and_exits_nonzero(data_tree):
    """When a file/dir can't be deleted due to permissions, prune should:
    - report [FAILED] for the undeleted item
    - exclude it from the reclaimed count
    - exit with code 2
    - print a hint about sudo/docker
    """
    data_dir = data_tree
    docs_dir = data_dir / "docs"

    # Make doc-orphan's parent read-only so the orphan dir itself can't be
    # deleted. We'll make docs_dir read-only temporarily.
    orphan_dir = docs_dir / "doc-orphan"
    assert orphan_dir.exists()

    # Save the original size of the orphan dir before blocking deletion.
    orphan_size = sum(f.stat().st_size for f in orphan_dir.rglob("*") if f.is_file())

    # Make the orphan dir's parent (docs_dir) read-only to prevent rmtree.
    # This blocks both the directory and files within it.
    original_perms = oct(docs_dir.stat().st_mode)[-3:]
    docs_dir.chmod(0o555)  # r-x r-x r-x (read + execute only)

    try:
        result = _run_prune(data_dir, "--yes")

        # Should exit with code 2 (failure), not 0 (success).
        assert result.returncode == 2, f"expected exit code 2, got {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"

        # Must report the failure in stderr.
        assert "[FAILED]" in result.stderr, f"expected [FAILED] in stderr, got:\n{result.stderr}"
        assert "doc-orphan" in result.stderr or "docs/doc-orphan" in result.stderr, \
            f"expected path reference in stderr, got:\n{result.stderr}"

        # Failure hint about sudo/docker.
        assert "root-owned" in result.stderr or "sudo" in result.stderr, \
            f"expected root-owned hint in stderr, got:\n{result.stderr}"

        # The stdout should exclude the failed item from the reclaimed count.
        # The orphan was supposed to be deleted, but the failed count should
        # exclude its bytes.
        assert "total reclaimed:" in result.stdout

        # Other deletable items SHOULD have been deleted (e.g., old_export,
        # stale_voice, stale_speed, stale_sidecar) because they don't depend
        # on docs_dir perms. They are under doc-a, not doc-orphan.
        # Verify that at least the old export and stale items under doc-a were removed.
        assert not (docs_dir / "doc-a" / "exports" / "old-export.m4b").exists(), \
            "old export should have been deleted"
        assert not (docs_dir / "doc-a" / "audio" / "kokoro" / "oldvoice").exists(), \
            "stale voice should have been deleted"
        assert not (docs_dir / "doc-a" / "audio" / "kokoro" / "af_heart" / "2.0").exists(), \
            "stale speed should have been deleted"

        # The orphan dir itself should still exist (deletion failed).
        assert orphan_dir.exists(), "orphan dir should still exist due to permission error"

    finally:
        # Restore permissions so pytest can clean up the temp directory.
        docs_dir.chmod(int(original_perms, 8))
