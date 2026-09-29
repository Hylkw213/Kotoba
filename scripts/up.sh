#!/usr/bin/env bash
# Bring the app up: preflight check, build, start, and wait until it
# answers. This is `just up`, and also works without `just` installed:
#
#     ./scripts/up.sh
#
# Starts the api plus one Kokoro container. The other engines are started
# separately, see README.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

./scripts/doctor.sh
./scripts/detect-gpu.sh >/dev/null

echo "==> Building the shared engine base image (first run downloads torch; this is the slow part)"
docker compose build engine-base

SERVICES=(api engine-kokoro)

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
