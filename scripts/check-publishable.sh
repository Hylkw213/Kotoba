#!/usr/bin/env bash
# Publish guard: fails if a dependency we deliberately removed (or that is
# proprietary) has crept back into what the release would ship.
#
#   ./scripts/check-publishable.sh     # exit 0 = OK to publish, 1 = not
#
# Run by scripts/release-app.sh and scripts/release-aur.sh before they make
# anything public.
#
# Checks packages/textpipe/pyproject.toml's dependencies, the resolved
# dependency trees in apps/api/uv.lock and packages/textpipe/uv.lock, and
# the desktop app's runtime lock files (apps/desktop/runtime/*.txt, what
# users' machines install) for:
#   pymupdf-layout                        proprietary (not open source at all);
#                                         must never ship
#   pymupdf, pymupdf4llm                  AGPL-3.0 / Artifex commercial; replaced
#                                         by pypdfium2 (ADR 0026). Compatible
#                                         with Kotoba's AGPL since ADR 0034, but
#                                         kept blocked so we don't churn back.
#   ebooklib                              AGPL-3.0 (EPUB import); replaced by
#                                         textpipe's own epub_reader.py (same)
# All are gone from the tree; they stay blocked so they can't creep back.
# Remove a name from BLOCKED below only once it's gone from all of these
# files and the change is deliberate, never to get a release out.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

case "${1:-}" in
    -h|--help) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    "") ;;
    *) echo "FAIL: unknown argument $1 (--help for usage)" >&2; exit 1 ;;
esac

python3 - "$REPO_ROOT" <<'EOF'
import re
import sys
import tomllib
from pathlib import Path

BLOCKED = {"pymupdf", "pymupdf4llm", "pymupdf-layout", "ebooklib"}

root = Path(sys.argv[1])
def norm(name: str) -> str:  # PEP 503 name normalization
    return re.sub(r"[-_.]+", "-", name).lower()

found = []
pyproject = root / "packages/textpipe/pyproject.toml"
for dep in tomllib.loads(pyproject.read_text())["project"]["dependencies"]:
    name = norm(re.match(r"\s*([A-Za-z0-9._-]+)", dep).group(1))
    if name in BLOCKED:
        found.append(f"{name}  ({pyproject.relative_to(root)}: {dep!r})")

for lock in (root / "apps/api/uv.lock", root / "packages/textpipe/uv.lock"):
    if not lock.exists():
        continue
    for pkg in tomllib.loads(lock.read_text()).get("package", []):
        name = norm(pkg["name"])
        if name in BLOCKED:
            found.append(f"{name}  ({lock.relative_to(root)}: {pkg['name']} {pkg.get('version', '')})")

# The desktop runtime's pip-compile output: one "name==version \" line per
# package, then hash and "# via" lines.
for req in sorted((root / "apps/desktop/runtime").glob("requirements-*.txt")):
    for line in req.read_text().splitlines():
        m = re.match(r"([A-Za-z0-9._-]+)(?:\[[^\]]*\])?\s*(?:==|@)", line)
        if m and norm(m.group(1)) in BLOCKED:
            found.append(f"{norm(m.group(1))}  ({req.relative_to(root)}: {line.rstrip(' \\')})")

if found:
    print("FAIL: refusing to publish: these dependencies are blocked (pymupdf-layout is", file=sys.stderr)
    print("      proprietary; the others were replaced on purpose, see ADR 0026 and", file=sys.stderr)
    print("      ADR 0034):", file=sys.stderr)
    for line in found:
        print(f"        {line}", file=sys.stderr)
    print("      Remove them before publishing.", file=sys.stderr)
    sys.exit(1)
print("==> publish guard: no blocked dependencies found")
EOF
