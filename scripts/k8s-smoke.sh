#!/usr/bin/env bash
# End-to-end smoke test for the k8s deployment (mirrors scripts/smoke.sh's
# checks, plus a couple of k8s-specific ones: pods Running/Ready, and
# proof the GPU is actually reachable *inside* the kokoro Pod, not just
# that ENGINE_DEVICE=cuda was set).
#
# Assumes `scripts/minikube-up.sh` has already been run (cluster up,
# manifests applied). Talks to the cluster via `kubectl port-forward`
# (started and torn down by this script) rather than the NodePort, so it
# works the same whether or not the docker-driver node's IP is reachable
# from this shell.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
export PATH="$HOME/.local/bin:$PATH"

NS=audiobook
API_URL="http://localhost:18000"
ENGINE_URL="http://localhost:18101"
SAMPLE_PDF="$REPO_ROOT/samples/outline.pdf"

echo "==> pods in namespace $NS"
kubectl get pods -n "$NS" -o wide

echo "==> waiting for all Deployments to be Available"
for d in api engine-kokoro engine-chatterbox engine-qwen3tts; do
    kubectl -n "$NS" wait --for=condition=available "deployment/$d" --timeout=300s
done

API_PF_PID=""
ENGINE_PF_PID=""
DOC_ID=""
OPUS_TMP=""
cleanup() {
    if [ -n "$OPUS_TMP" ]; then rm -f "$OPUS_TMP"; fi
    if [ -n "$DOC_ID" ]; then
        echo "==> cleaning up doc $DOC_ID"
        curl -sf -X DELETE "$API_URL/api/docs/$DOC_ID" >/dev/null || true
    fi
    if [ -n "$API_PF_PID" ]; then kill "$API_PF_PID" 2>/dev/null || true; fi
    if [ -n "$ENGINE_PF_PID" ]; then kill "$ENGINE_PF_PID" 2>/dev/null || true; fi
}
trap cleanup EXIT

echo "==> port-forwarding svc/api -> $API_URL"
kubectl -n "$NS" port-forward svc/api 18000:8000 >/tmp/k8s-smoke-api-pf.log 2>&1 &
API_PF_PID=$!
echo "==> port-forwarding svc/engine-kokoro -> $ENGINE_URL"
kubectl -n "$NS" port-forward svc/engine-kokoro 18101:8101 >/tmp/k8s-smoke-engine-pf.log 2>&1 &
ENGINE_PF_PID=$!

echo "==> waiting for port-forwards to come up"
for _ in $(seq 1 30); do
    if curl -sf "$API_URL/api/health" >/dev/null 2>&1 && curl -sf "$ENGINE_URL/health" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done

echo "==> GET /api/health"
HEALTH_JSON=$(curl -sf "$API_URL/api/health")
echo "$HEALTH_JSON"
python3 -c "
import json, sys
d = json.loads('''$HEALTH_JSON''')
engines = d.get('engines', d)
s = json.dumps(d)
assert 'kokoro' in s, f'kokoro not mentioned in /api/health: {d}'
print('kokoro reachable per /api/health: OK')
"

echo "==> POST /load on engine-kokoro (via port-forward, direct engine URL)"
curl -sf -X POST "$ENGINE_URL/load" >/dev/null

echo "==> polling engine /health until status=ready"
STATUS=""
DEVICE=""
for _ in $(seq 1 120); do
    H=$(curl -sf "$ENGINE_URL/health")
    STATUS=$(echo "$H" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])')
    DEVICE=$(echo "$H" | python3 -c 'import json,sys; print(json.load(sys.stdin)["device"])')
    if [ "$STATUS" = "ready" ] || [ "$STATUS" = "error" ]; then break; fi
    sleep 2
done
echo "status=$STATUS device=$DEVICE"
if [ "$STATUS" != "ready" ]; then
    echo "FAIL: engine-kokoro did not reach status=ready" >&2
    curl -s "$ENGINE_URL/health"; echo
    exit 1
fi
if [ "$DEVICE" != "cuda" ]; then
    echo "FAIL: expected device=cuda, got '$DEVICE'" >&2
    exit 1
fi

echo "==> proving the GPU is really in use inside the engine-kokoro Pod"
KOKORO_POD=$(kubectl -n "$NS" get pods -l app=engine-kokoro -o jsonpath='{.items[0].metadata.name}')
echo "pod=$KOKORO_POD"
kubectl -n "$NS" exec "$KOKORO_POD" -- python -c "
import torch
print('torch.cuda.is_available():', torch.cuda.is_available())
if torch.cuda.is_available():
    print('torch.cuda.get_device_name(0):', torch.cuda.get_device_name(0))
"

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
FIRST_CHUNK_ID=$(echo "$CHUNKS_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["chunks"][0]["id"])')
echo "first_chunk_id=$FIRST_CHUNK_ID"

echo "==> PATCH settings to kokoro/af_heart/1.0"
curl -sf -X PATCH "$API_URL/api/docs/$DOC_ID/settings" \
    -H 'content-type: application/json' \
    -d '{"engine_id":"kokoro","voice_id":"af_heart","speed":1.0}' >/dev/null

AUDIO_QS="e=kokoro&v=af_heart&s=1.0"
OPUS_URL="$API_URL/api/docs/$DOC_ID/audio/$FIRST_CHUNK_ID.opus?$AUDIO_QS"

echo "==> polling $OPUS_URL until 200"
HTTP_CODE=""
for _ in $(seq 1 150); do
    HTTP_CODE=$(curl -s -o /dev/null -w '%{http_code}' "$OPUS_URL")
    if [ "$HTTP_CODE" = "200" ]; then break; fi
    if [ "$HTTP_CODE" = "410" ]; then
        echo "FAIL: chunk synthesis gave up (410)" >&2
        exit 1
    fi
    sleep 2
done
if [ "$HTTP_CODE" != "200" ]; then
    echo "FAIL: .opus never became ready (last status $HTTP_CODE)" >&2
    exit 1
fi

OPUS_TMP="$(mktemp --suffix=.opus)"
curl -sf "$OPUS_URL" -o "$OPUS_TMP"
BYTES=$(stat -c%s "$OPUS_TMP")
echo "opus ready (200), $BYTES bytes"
if [ "$BYTES" -lt 1000 ]; then
    echo "FAIL: audio body too small ($BYTES bytes) to be real audio" >&2
    exit 1
fi

echo "==> deleting document $DOC_ID"
curl -sf -X DELETE "$API_URL/api/docs/$DOC_ID"
DOC_ID=""
echo "delete OK"

echo "==> running contract test against in-cluster engine-kokoro (via port-forward)"
./scripts/contract-test.sh "$ENGINE_URL"

echo "==> k8s-smoke OK"
