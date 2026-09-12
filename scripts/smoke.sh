#!/usr/bin/env bash
# End-to-end smoke test.
#
# M0: brings up api + engine-kokoro, waits for both to answer /health, loads
# Kokoro, and does one synth + a basic API check. From M2 onward this grows
# into the full upload -> extract -> chunk -> synth -> opus flow described
# in the plan's "Testing strategy -> E2E" section (`scripts/smoke.sh`):
# upload samples/outline.pdf, poll ready, PATCH settings, poll .opus 200,
# ffprobe-assert opus + duration, assert word timings in .json.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

API_URL="http://localhost:8000"
ENGINE_URL="http://localhost:8101"

echo "==> bringing up api + engine-kokoro"
docker compose up -d --wait api engine-kokoro

echo "==> waiting for engine-kokoro /health"
for _ in $(seq 1 60); do
    if curl -sf "$ENGINE_URL/health" >/dev/null; then break; fi
    sleep 2
done
curl -sf "$ENGINE_URL/health"
echo

echo "==> loading kokoro (first load pulls ~0.3 GB + MIOpen warm-up; can take minutes)"
curl -sf -X POST "$ENGINE_URL/load" >/dev/null
for _ in $(seq 1 300); do
    warm=$(curl -sf "$ENGINE_URL/health" | python3 -c 'import json,sys; print(json.load(sys.stdin)["warm"])')
    if [ "$warm" = "True" ]; then break; fi
    sleep 2
done
curl -sf "$ENGINE_URL/health"
echo

echo "==> synthesizing sample sentence"
curl -sf -X POST "$ENGINE_URL/synthesize" \
    -H 'content-type: application/json' \
    -d '{"text":"Hello world, this is Kokoro speaking.","voice":"af_heart"}' \
    | python3 -c 'import json,sys; b=json.load(sys.stdin); print("duration_s=", b["duration_s"], "timing_source=", b["timing_source"], "n_words=", len(b["words"] or []))'

echo "==> checking api /api/engines and /api/health"
curl -sf "$API_URL/api/health"
echo
curl -sf "$API_URL/api/engines" | python3 -m json.tool

echo "==> smoke OK"
