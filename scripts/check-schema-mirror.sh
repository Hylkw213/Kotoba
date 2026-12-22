#!/usr/bin/env bash
# Assert that the api's copies of engines/common code stay the same as the
# originals (the api can't import `engines`, which pulls in torch):
#
# - apps/api/app/engine_schemas.py, a verbatim mirror of
#   engines/common/schemas.py (see CLAUDE.md, "The engine HTTP contract");
# - apps/api/app/security.py, a copy of engines/common/security.py; lines
#   marked `# mirror: differs` (defaults, log text) are left out;
# - `bind_and_report` in apps/api/app/serve.py, a copy of the one in
#   engines/common/listen.py.
#
# Each pair is compared from the first top-level import line onward (the
# module docstrings differ).
# Usage: check-schema-mirror.sh [source.py mirror.py]   (one pair only)
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

body() { awk '/^(import|from) /{p=1} p' "$1" | grep -v '# mirror: differs$' || true; }
func() { awk -v name="$2" '$0 ~ "^def " name "\\(" {p=1; print; next} p && /^[^ \t\n]/ {exit} p' "$1"; }

fail=0
same() {  # LABEL SRC MIRROR TEXT_OF_SRC TEXT_OF_MIRROR
  if [ -z "$4" ]; then echo "ERROR: nothing to compare in $2 ($1)" >&2; fail=1; return; fi
  if ! diff -u --label "$2" --label "$3" <(printf '%s\n' "$4") <(printf '%s\n' "$5"); then
    echo "ERROR: $3 is out of sync with $2 ($1, diff above). Edit both identically." >&2
    fail=1
  fi
}

if [ $# -eq 2 ]; then
  same "mirror" "$1" "$2" "$(body "$1")" "$(body "$2")"
else
  s="$root/engines/common/schemas.py" m="$root/apps/api/app/engine_schemas.py"
  same "schemas; then run 'just contract'" "$s" "$m" "$(body "$s")" "$(body "$m")"
  s="$root/engines/common/security.py" m="$root/apps/api/app/security.py"
  same "security" "$s" "$m" "$(body "$s")" "$(body "$m")"
  s="$root/engines/common/listen.py" m="$root/apps/api/app/serve.py"
  same "bind_and_report" "$s" "$m" "$(func "$s" bind_and_report)" "$(func "$m" bind_and_report)"
fi
[ "$fail" -eq 0 ] || exit 1
echo "schema mirror OK"
