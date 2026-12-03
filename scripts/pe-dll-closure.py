"""Print the DLLs a Windows program needs from its own folder, one per line.

    uv run --with pefile python -I scripts/pe-dll-closure.py <dir> <exe>...

Follows the import tables of each <exe> (and of every DLL they pull in)
transitively, keeping only names that exist in <dir> (case-insensitive,
as Windows matches them); system DLLs (KERNEL32.dll, ...) aren't there and
drop out. Used by scripts/fetch-windows-tools.sh to copy only what
tesseract.exe needs out of an installer that also ships the training tools
and their GTK stack.
"""

from __future__ import annotations

import os
import sys

import pefile


def closure(folder: str, programs: list[str]) -> list[str]:
    have = {name.lower(): name for name in os.listdir(folder)}
    seen: set[str] = set()
    todo = [p.lower() for p in programs]
    while todo:
        name = todo.pop()
        if name in seen or name not in have:
            continue
        seen.add(name)
        pe = pefile.PE(os.path.join(folder, have[name]), fast_load=True)
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
        for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", []):
            todo.append(entry.dll.decode("ascii", "replace").lower())
        pe.close()
    return sorted(have[n] for n in seen if n.endswith(".dll"))


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    for dll in closure(sys.argv[1], sys.argv[2:]):
        print(dll)
