#!/usr/bin/env bash
# Chaos level 1 (api): schemathesis against every endpoint of a throwaway
# api (temp DATA_DIR and HOME, no engine, HOST_HOME unset so no library
# folder can be set), then a summary of real problems: 5xx answers other
# than "engine unreachable", and tracebacks in the api log.
#
#   scripts/chaos/api-fuzz.sh [examples-per-endpoint]
set -euo pipefail
examples="${1:-40}"
root="$(cd "$(dirname "$0")/../.." && pwd)"
work="$(mktemp -d -t kotoba-api-fuzz-XXXXXX)"
port="${CHAOS_API_PORT:-18778}"
mkdir -p "$work/data" "$work/home"
cd "$root/apps/api"
DATA_DIR="$work/data" HOME="$work/home" HF_HOME="${HF_HOME:-$HOME/.cache/huggingface}" \
    setsid uv run uvicorn app.main:app --host 127.0.0.1 --port "$port" >"$work/api.log" 2>&1 &
api=$!
trap 'kill -- -$api 2>/dev/null || true' EXIT
for _ in $(seq 1 90); do curl -sf "http://127.0.0.1:$port/api/health" >/dev/null && break; sleep 1; done
curl -sf -F "file=@$root/samples/outline.epub" "http://127.0.0.1:$port/api/docs" >/dev/null
set +e
uv run schemathesis run "http://127.0.0.1:$port/openapi.json" \
    --checks all --max-examples "$examples" --workers 4 --seed "${CHAOS_SEED:-1}" --request-timeout 20 \
    --exclude-path /api/shutdown --exclude-path-regex 'events$|/stream' \
    --report junit --report-dir "$work/report" >"$work/schemathesis.txt" 2>&1
set -e
echo "work dir: $work"
grep -E "^\s+❌|generated" "$work/schemathesis.txt" || true
echo
echo "5xx other than 'engine unreachable':"
grep -E '^\[5[0-9][0-9]\]' -A2 "$work/schemathesis.txt" | grep -v "unreachable" | grep -E '^\[5' || echo "  none"
echo "kinds of traceback in the api log (engine-unreachable ones are expected, no engine runs):"
grep -E "^[A-Za-z_.]+(Error|Exception)\b" "$work/api.log" | sed -E "s/'[^']*'/'…'/g" | sort | uniq -c | sort -rn | head -20 || true
