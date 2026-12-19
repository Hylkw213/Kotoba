#!/usr/bin/env bash
# Assert the committed generated API types match what the api's OpenAPI
# schema currently produces (issue #110): a Python model change that
# doesn't regenerate apps/api/openapi.json + apps/web/src/api/openapi.d.ts
# fails here instead of still compiling and only misbehaving in use.
# Usage: check-api-types.sh
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
"$root/scripts/generate-api-types.sh" "$tmp/openapi.json" "$tmp/openapi.d.ts"

fail=0
for pair in "apps/api/openapi.json:openapi.json" \
            "apps/web/src/api/openapi.d.ts:openapi.d.ts"; do
  committed="$root/${pair%%:*}"
  generated="$tmp/${pair##*:}"
  if ! diff -u --label "committed: $committed" --label "generated: $generated" \
      "$committed" "$generated"; then
    fail=1
  fi
done
if [ "$fail" = 1 ]; then
  echo "ERROR: generated API types out of date." >&2
  echo "Run 'just generate-api-types' and commit the result." >&2
  exit 1
fi
echo "api types in sync"
