#!/usr/bin/env bash
# Publish guard: fails if anything that can't be distributed under Kotoba's
# license (PolyForm Noncommercial, see LICENSE and ADR 0026) is still a
# dependency of what the release would ship.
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
#   pymupdf, pymupdf4llm, pymupdf-layout  AGPL-3.0 / proprietary; replaced
#                                         by pypdfium2 (ADR 0026)
#   ebooklib                              AGPL-3.0 too (EPUB import);
#                                         replaced by textpipe's own
#                                         epub_reader.py (ADR 0026)
# Both are gone from the tree; they stay blocked so they can't creep back.
# AGPL forbids adding restrictions such as "noncommercial only", so none of
# these may ship in a release. Remove a name from BLOCKED below only once
# it's gone from all of these files, never to get a release out.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

case "${1:-}" in
    -h|--help) sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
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
    print("FAIL: refusing to publish: these dependencies can't be distributed under Kotoba's", file=sys.stderr)
    print("      PolyForm Noncommercial license (AGPL / proprietary; see ADR 0026 and", file=sys.stderr)
    print("      THIRD_PARTY_NOTICES.md):", file=sys.stderr)
    for line in found:
        print(f"        {line}", file=sys.stderr)
    print("      Nothing goes public until they're replaced.", file=sys.stderr)
    sys.exit(1)
print("==> publish guard: no AGPL/proprietary dependencies found")
EOF
