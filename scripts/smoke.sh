#!/usr/bin/env bash
# End-to-end smoke test.
#
# M3: upload samples/outline.pdf -> poll extraction ready -> PATCH settings
# to kokoro/af_heart/1.0 -> read the first chunk id from /chunks -> poll its
# .opus until 200 -> ffprobe-assert it's Opus audio with duration > 0.5s ->
# assert its .json sidecar has >= 1 word -> clean up the doc. Exits non-zero
# on any failure.
#
# Normally brings the api + engine-kokoro compose services up itself
# (`docker compose up -d --wait`) and talks to them on their default ports.
# For manual runs against an already-running server (e.g. `uvicorn` on the
# host against a live engine container, as when developing without
# rebuilding images), set API_URL (and optionally ENGINE_URL) and this
# script skips the compose step entirely and just talks to what's already
# up:
#
#   API_URL=http://localhost:8010 ENGINE_URL=http://localhost:8101 ./scripts/smoke.sh
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

EXTERNAL_SERVER=0
if [ -n "${API_URL:-}" ]; then
    EXTERNAL_SERVER=1
fi
API_URL="${API_URL:-http://localhost:8000}"
ENGINE_URL="${ENGINE_URL:-http://localhost:8101}"
SAMPLE_PDF="$REPO_ROOT/samples/outline.pdf"

DOC_ID=""
OPUS_TMP=""
cleanup() {
    if [ -n "$OPUS_TMP" ]; then
        rm -f "$OPUS_TMP"
    fi
    if [ -n "$DOC_ID" ]; then
        echo "==> cleaning up $DOC_ID"
        curl -sf -X DELETE "$API_URL/api/docs/$DOC_ID" >/dev/null || true
    fi
}
trap cleanup EXIT

if [ "$EXTERNAL_SERVER" -eq 0 ]; then
    echo "==> bringing up api + engine-kokoro"
    docker compose up -d --wait api engine-kokoro

    echo "==> waiting for engine-kokoro /health"
    for _ in $(seq 1 60); do
        if curl -sf "$ENGINE_URL/health" >/dev/null; then break; fi
        sleep 2
    done
else
    echo "==> using externally-managed server at $API_URL (engine at $ENGINE_URL)"
fi

echo "==> checking api /api/health"
curl -sf "$API_URL/api/health"
echo

echo "==> uploading $SAMPLE_PDF"
UPLOAD_JSON=$(curl -sf -X POST "$API_URL/api/docs" -F "file=@${SAMPLE_PDF};type=application/pdf")
DOC_ID=$(echo "$UPLOAD_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "doc_id=$DOC_ID"

echo "==> polling for extraction to finish"
STATUS=""
for _ in $(seq 1 60); do
    STATUS=$(curl -sf "$API_URL/api/docs/$DOC_ID" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])')
    if [ "$STATUS" = "ready" ] || [ "$STATUS" = "failed" ]; then break; fi
    sleep 1
done
if [ "$STATUS" != "ready" ]; then
    echo "FAIL: document did not reach status=ready (got '$STATUS')" >&2
    exit 1
fi
echo "status=$STATUS"

echo "==> reading first chunk id"
CHUNKS_JSON=$(curl -sf "$API_URL/api/docs/$DOC_ID/chunks")
CHUNK_COUNT=$(echo "$CHUNKS_JSON" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["chunks"]))')
if [ "$CHUNK_COUNT" -lt 1 ]; then
    echo "FAIL: document has no chunks" >&2
    exit 1
fi
FIRST_CHUNK_ID=$(echo "$CHUNKS_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["chunks"][0]["id"])')
echo "chunk_count=$CHUNK_COUNT first_chunk_id=$FIRST_CHUNK_ID"

echo "==> PATCH settings to kokoro/af_heart/1.0"
curl -sf -X PATCH "$API_URL/api/docs/$DOC_ID/settings" \
    -H 'content-type: application/json' \
    -d '{"engine_id":"kokoro","voice_id":"af_heart","speed":1.0}' >/dev/null

# Nothing is synthesized until a player asks for it (README "When audio
# gets generated"): do what the reader does on play.
echo "==> requesting synthesis of $FIRST_CHUNK_ID"
curl -sf -X POST "$API_URL/api/docs/$DOC_ID/synthesis/priority" \
    -H 'content-type: application/json' \
    -d "{\"chunk_ids\":[\"$FIRST_CHUNK_ID\"]}" >/dev/null

AUDIO_QS="e=kokoro&v=af_heart&s=1.0"
OPUS_URL="$API_URL/api/docs/$DOC_ID/audio/$FIRST_CHUNK_ID.opus?$AUDIO_QS"
JSON_URL="$API_URL/api/docs/$DOC_ID/audio/$FIRST_CHUNK_ID.json?$AUDIO_QS"

echo "==> polling $OPUS_URL until 200 (first-run Kokoro load/warm-up can take a while)"
HTTP_CODE=""
for _ in $(seq 1 300); do
    HTTP_CODE=$(curl -s -o /dev/null -w '%{http_code}' "$OPUS_URL")
    if [ "$HTTP_CODE" = "200" ]; then break; fi
    if [ "$HTTP_CODE" = "410" ]; then
        echo "FAIL: chunk synthesis gave up (410)" >&2
        curl -s "$OPUS_URL"
        echo
        exit 1
    fi
    sleep 2
done
if [ "$HTTP_CODE" != "200" ]; then
    echo "FAIL: .opus never became ready (last status $HTTP_CODE)" >&2
    exit 1
fi
echo "opus ready (200)"

OPUS_TMP="$(mktemp --suffix=.opus)"
curl -sf "$OPUS_URL" -o "$OPUS_TMP"

echo "==> ffprobe: asserting opus codec + duration > 0.5s"
PROBE_JSON=$(ffprobe -v quiet -print_format json -show_format -show_streams "$OPUS_TMP")
CODEC=$(echo "$PROBE_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["streams"][0]["codec_name"])')
DURATION=$(echo "$PROBE_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["format"]["duration"])')
echo "codec=$CODEC duration=$DURATION"
if [ "$CODEC" != "opus" ]; then
    echo "FAIL: expected codec 'opus', got '$CODEC'" >&2
    exit 1
fi
python3 -c "import sys; sys.exit(0 if float('$DURATION') > 0.5 else 1)" || {
    echo "FAIL: duration $DURATION is not > 0.5s" >&2
    exit 1
}

echo "==> checking .json sidecar has >= 1 word"
WORD_COUNT=$(curl -sf "$JSON_URL" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d["words"] or []))')
echo "word_count=$WORD_COUNT"
if [ "$WORD_COUNT" -lt 1 ]; then
    echo "FAIL: .json sidecar has no words" >&2
    exit 1
fi

echo "==> smoke OK"
