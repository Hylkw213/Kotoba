#!/usr/bin/env bash
# Proof of concept (issue #166): an always-on Kotoba server for the phone.
#
#   ./scripts/server.sh up           build and start (again after a git pull)
#   ./scripts/server.sh pair         show the QR code that pairs a phone
#   ./scripts/server.sh phones       list paired phones
#   ./scripts/server.sh unpair ID    remove a paired phone
#   ./scripts/server.sh stats        connections, memory and disk use
#   ./scripts/server.sh logs         follow the logs
#   ./scripts/server.sh down         stop, until the next `up`
#
# The library, the pairings and the log of connections are in ./server-data
# (or $KOTOBA_SERVER_DATA). How to use it: docs/server-poc.md.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# Same choice as scripts/detect-gpu.sh; set here so .env's COMPOSE_FILE
# (for the normal `just up` stack) doesn't matter. KOTOBA_SERVER_CPU=1 leaves
# out the GPU, to compare the two.
FILES=docker-compose.yml
if [ -e /dev/kfd ] && [ -z "${KOTOBA_SERVER_CPU:-}" ]; then FILES+=:compose.gpu.yml; fi
export COMPOSE_FILE="$FILES:compose.server.yml"
export COMPOSE_PATH_SEPARATOR=:

in_container() { docker compose exec "$@"; }

case "${1:-}" in
    up)
        ./scripts/detect-gpu.sh >/dev/null # the GPU's group ids, in .env
        echo "==> Building (the first time downloads several GB)"
        docker compose build engine-base
        docker compose up -d --build api engine-kokoro phone
        echo "==> Waiting for Kotoba to answer"
        for _ in $(seq 1 90); do
            if curl -sf http://127.0.0.1:8000/api/health >/dev/null &&
                in_container -T phone node scripts/phone-server.js health >/dev/null 2>&1; then
                echo "Kotoba is running, and starts again by itself. Pair a phone with: ./scripts/server.sh pair"
                exit 0
            fi
            sleep 2
        done
        echo "FAIL: Kotoba didn't come up within 3 minutes. See: ./scripts/server.sh logs" >&2
        exit 1
        ;;
    pair | phones)
        in_container phone node scripts/phone-server.js "$1"
        ;;
    unpair)
        in_container phone node scripts/phone-server.js unpair "${2:-}"
        ;;
    stats)
        echo "==> Phones"
        in_container -T phone node scripts/phone-server.js phones
        echo "==> Connections per day (from the phone service's log)"
        in_container -T phone node -e '
            const days = {};
            for (const l of require("fs").readFileSync("/data/phone/events.log", "utf8").split("\n")) {
                let e;
                try { e = JSON.parse(l); } catch { continue; }
                const d = (days[e.at.slice(0, 10)] ??= {});
                d[e.type] = (d[e.type] || 0) + 1;
            }
            for (const [d, c] of Object.entries(days)) console.log(d, Object.entries(c).map(([k, n]) => `${k}: ${n}`).join(", "));'
        echo "==> Memory and CPU now"
        docker compose ps -q | xargs docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}'
        echo "==> Disk"
        docker compose exec -T api du -sh /data /models
        ;;
    logs) docker compose logs -f --tail 100 ;;
    down) docker compose down ;;
    *)
        sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
        exit 2
        ;;
esac
