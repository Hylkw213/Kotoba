#!/usr/bin/env bash
# Bring the app up: preflight check, build, start, and wait until it
# answers. This is `just up`, and also works without `just` installed:
#
#     ./scripts/up.sh
#
# Starts the api plus KOKORO_REPLICAS Kokoro containers (from .env; set by
# scripts/detect-gpu.sh to 6 on a ROCm host, 1 on CPU -- edit it to
# change). The other engines are started separately, see README.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

./scripts/doctor.sh
./scripts/detect-gpu.sh >/dev/null

echo "==> Building the shared engine base image (first run downloads torch; this is the slow part)"
docker compose build engine-base

REPLICAS=$(grep -E '^KOKORO_REPLICAS=' .env | tail -n1 | cut -d= -f2)
case "$REPLICAS" in
    [1-6]) ;;
    *) echo "==> KOKORO_REPLICAS='$REPLICAS' in .env is not 1-6; using 1" >&2; REPLICAS=1 ;;
esac

SERVICES=(api engine-kokoro)
URLS="http://engine-kokoro:8101"
for i in $(seq 2 "$REPLICAS"); do
    SERVICES+=("engine-kokoro-$i")
    URLS="$URLS,http://engine-kokoro-$i:8101"
done
# Point the api at exactly the replicas we start (empty = engines.yaml's
# full pool of 6). Replicas above the count that are still running from
# an earlier, larger setting get stopped.
if [ "$REPLICAS" -lt 6 ]; then
    export ENGINE_URLS_KOKORO="$URLS"
    EXTRA=()
    for i in $(seq $((REPLICAS + 1)) 6); do [ "$i" -ge 2 ] && EXTRA+=("engine-kokoro-$i"); done
    [ "${#EXTRA[@]}" -gt 0 ] && docker compose rm -sf "${EXTRA[@]}" >/dev/null 2>&1 || true
else
    export ENGINE_URLS_KOKORO=""
fi

echo "==> Starting ${SERVICES[*]}"
docker compose up -d --build "${SERVICES[@]}"

echo "==> Waiting for the app to answer on http://localhost:8000"
for _ in $(seq 1 90); do
    if curl -sf http://localhost:8000/api/health >/dev/null; then
        echo
        echo "Kotoba is running: open http://localhost:8000"
        echo "(first playback loads the voice model, give it up to a minute)"
        echo "Stop it with: just down   Logs: just logs"
        exit 0
    fi
    sleep 2
done
echo "FAIL: the api didn't come up within 3 minutes. Logs: docker compose logs api" >&2
exit 1
