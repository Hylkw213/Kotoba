#!/usr/bin/env python3
"""For scripts/lock-desktop-runtime.sh: works on `uv pip compile` lock files.

    split-lock.py ALL BASE NODEPS   the packages of ALL that aren't in BASE,
                                    plus kittenml from NODEPS
    split-lock.py --pins < LOCK     just its `name==version` lines
"""

import re
import sys
from pathlib import Path

_PACKAGE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(==| @ )")


def blocks(text: str) -> dict[str, str]:
    """Every package's lines (pin, hashes, "# via" comments), by name."""
    out: dict[str, str] = {}
    name = None
    for line in text.splitlines(keepends=True):
        m = _PACKAGE.match(line)
        if m:
            name = re.sub(r"[-_.]+", "-", m[1]).lower()
            out[name] = ""
        if name:
            out[name] += line
    return out


def main(argv: list[str]) -> None:
    if argv == ["--pins"]:
        for block in blocks(sys.stdin.read()).values():
            print(block.splitlines()[0].rstrip(" \\"))
        return
    everything, base, nodeps = (blocks(Path(p).read_text()) for p in argv)
    missing = [n for n, b in base.items() if n not in everything or everything[n].splitlines()[0] != b.splitlines()[0]]
    if missing:
        sys.exit(f"the base isn't part of the whole: {', '.join(missing)}")
    models = {n: b for n, b in everything.items() if n not in base}
    models["kittenml"] = nodeps["kittenml"]
    sys.stdout.write("".join(models[n] for n in sorted(models)))


if __name__ == "__main__":
    main(sys.argv[1:])
