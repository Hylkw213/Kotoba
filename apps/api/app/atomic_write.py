"""Writing a whole file so a reader sees the old content or the new, never half.

The data goes to a temporary file next to the target (same folder, so the
rename can't cross file systems), then `os.replace` puts it in place. The
temporary name is unique per call, so two writers of the same file at once
can't interleave into one temporary file; it ends in `.tmp`, and is removed
whatever happens.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def temp_beside(path: Path) -> Iterator[Path]:
    """A unique temporary path next to `path`, removed on the way out (a
    no-op once it has been renamed into place). For a caller that decides
    itself whether, and under which lock, to `os.replace` it."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        yield tmp
    finally:
        tmp.unlink(missing_ok=True)


def write_atomic(path: Path, data: bytes | str, *, fsync: bool = False) -> None:
    """Puts `data` (text is written as UTF-8) in `path` in one rename.
    `fsync`: flush it to the disk first, for a file whose only other copy is
    about to be deleted. Raises OSError; the target is then untouched."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    with temp_beside(path) as tmp:
        with open(tmp, "wb") as f:
            f.write(raw)
            if fsync:
                f.flush()
                os.fsync(f.fileno())
        os.replace(tmp, path)
