#!/usr/bin/env bash
# Regenerate the web app's API types from the api's OpenAPI schema
# (issue #110). Two committed artifacts, both rewritten:
#   apps/api/openapi.json            the schema, written from the app
#                                    object without starting a server
#   apps/web/src/api/openapi.d.ts    openapi-typescript's output
#
# `apps/web/src/api/types.ts` stays a thin layer over the generated file
# (the handwritten parts are textpipe's wire types and SSE payloads, which
# have no response model). CI fails when the committed files are out of
# date (scripts/check-api-types.sh).
#
# Usage: generate-api-types.sh [OPENAPI_JSON_OUT] [TYPES_OUT]
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
json_out="${1:-$root/apps/api/openapi.json}"
ts_out="${2:-$root/apps/web/src/api/openapi.d.ts}"

# 1. The schema from the app object (no server, no lifespan).
# uv run resolves apps/api from its uv.lock (locked versions); --python 3.12
# matches CI (the api's requires-python is >=3.12,<3.13).
(
  cd "$root/apps/api"
  uv run --python 3.12 python - "$json_out" <<'PY'
import json
import sys

from app.main import app

with open(sys.argv[1], "w") as f:
    json.dump(app.openapi(), f, indent=2, sort_keys=True)
    f.write("\n")
PY
)

# 2. TypeScript types. openapi-typescript lives in its own package
# (tools/api-types/package-lock.json pins it and a TypeScript 5 it can
# compile with -- apps/web itself compiles with TypeScript 7), so it never
# shadows the web app's toolchain.
(
  cd "$root/tools/api-types"
  npm ci --no-audit --no-fund
  npm exec openapi-typescript -- "$json_out" -o "$ts_out"
)

echo "wrote $json_out"
echo "wrote $ts_out"
