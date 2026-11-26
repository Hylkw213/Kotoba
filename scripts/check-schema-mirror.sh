#!/usr/bin/env bash
# Assert that apps/api/app/engine_schemas.py stays a verbatim mirror of
# engines/common/schemas.py (see CLAUDE.md, "The engine HTTP contract").
# The two files differ only in the leading module docstring, so compare
# everything from the first top-level import line onward.
# Usage: check-schema-mirror.sh [source.py mirror.py]
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
src="${1:-$root/engines/common/schemas.py}"
mirror="${2:-$root/apps/api/app/engine_schemas.py}"

body() { awk '/^(import|from) /{p=1} p' "$1"; }

if ! diff -u --label "$src" --label "$mirror" <(body "$src") <(body "$mirror"); then
  echo "ERROR: $mirror is out of sync with $src (diff above)." >&2
  echo "Edit both files identically, then run 'just contract'." >&2
  exit 1
fi
if [ -z "$(body "$src")" ]; then echo "ERROR: no import line found in $src" >&2; exit 1; fi
echo "schema mirror OK"
