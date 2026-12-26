#!/usr/bin/env bash
# Python packages a worktree's api and Kokoro engine need (by its lock file)
# that the installed app's runtime, which the hub runs everything with, doesn't
# have: a branch that adds a
# dependency. Puts them in <dir>, for PYTHONPATH; does nothing when they are
# there already, or when none are missing.
#
#   scripts/hub/api-packages.sh <worktree> <runtime python> <dir>
set -euo pipefail
worktree="$1" python="$2" dir="$3"

missing="$("$python" - "$worktree/apps/desktop/runtime/requirements-cpu.txt" <<'PY'
import importlib.metadata as m
import sys

from packaging.requirements import Requirement

for line in open(sys.argv[1], encoding="utf-8"):
    if "==" not in line or line[0] in " #":
        continue
    r = Requirement(line.rstrip(" \\\n"))
    if r.marker and not r.marker.evaluate():
        continue
    try:
        m.version(r.name)
    except m.PackageNotFoundError:
        print(f"{r.name}{r.specifier}")
PY
)"
if [ "$(cat "$dir/.installed" 2>/dev/null || true)" = "$missing" ]; then exit 0; fi
rm -rf "$dir"
mkdir -p "$dir"
if [ -n "$missing" ]; then
    echo "$missing"
    uv pip install -q --python "$python" --target "$dir" --no-deps $missing
fi
printf '%s' "$missing" > "$dir/.installed"
