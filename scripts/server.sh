#!/usr/bin/env bash
# Proof of concept (issue #166): an always-on Kotoba server for the phone.
#
#   ./scripts/server.sh up           build and start (again after a git pull)
#   ./scripts/server.sh password     set the password phones sign in with
#   ./scripts/server.sh address      where phones reach it
#   ./scripts/server.sh phones       list the phones that are signed in
#   ./scripts/server.sh signout ID   sign a phone out
#   ./scripts/server.sh stats        connections, memory and disk use
#   ./scripts/server.sh logs         follow the logs
#   ./scripts/server.sh backup       back up the library (--audio: prepared audio too)
#   ./scripts/server.sh restore ZIP  replace the library with a backup's, also the desktop app's
#   ./scripts/server.sh down         stop, until the next `up`
#
# The library, the signed-in phones and the log of connections are in ./server-data
# (or $KOTOBA_SERVER_DATA). How to use it: docs/server-poc.md.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# A setting: from the environment, else from .env (where compose reads it too).
setting() {
    local value="${!1:-}"
    [ -n "$value" ] || value=$(sed -n "s/^$1=//p" .env 2>/dev/null | tail -1)
    echo "${value:-$2}"
}

# Same choice as scripts/detect-gpu.sh; set here so .env's COMPOSE_FILE
# (for the normal `just up` stack) doesn't matter. KOTOBA_SERVER_CPU=1 leaves
# out the GPU, to compare the two.
FILES=docker-compose.yml
if [ -e /dev/kfd ] && [ -z "$(setting KOTOBA_SERVER_CPU "")" ]; then FILES+=:compose.gpu.yml; fi
export COMPOSE_FILE="$FILES:compose.server.yml"
export COMPOSE_PATH_SEPARATOR=:

DATA=$(setting KOTOBA_SERVER_DATA ./server-data)
KOTOBA_APP_VERSION=$(sed -n 's/^  "version": "\(.*\)",$/\1/p' apps/desktop/package.json)
export KOTOBA_APP_VERSION

# More engines prepare one book faster on a graphics card; each takes about
# 1 GB of its memory and 1.5 GB of RAM. The api needs an address for each.
KOTOBA_SERVER_ENGINES=$(setting KOTOBA_SERVER_ENGINES 1)
export KOTOBA_SERVER_ENGINES
if [ "$KOTOBA_SERVER_ENGINES" -gt 1 ]; then
    hosts=$(seq -s, -f 'kotoba-server-engine-kokoro-%g' "$KOTOBA_SERVER_ENGINES")
    export KOTOBA_ENGINE_HOSTS="$hosts"
    KOTOBA_ENGINE_URLS="http://${hosts//,/:8101,http://}:8101"
    export KOTOBA_ENGINE_URLS
fi

in_container() { docker compose exec "$@"; }

library() { in_container -T api python - "$@" <scripts/server-library.py; }

phone_service() { in_container -T phone node scripts/phone-server.js "$@"; }

# `address` exits with 3 when there is no password yet.
has_password() { phone_service address >/dev/null </dev/null; }

set_password() {
    if [ ! -t 0 ]; then
        echo "No password yet, so no phone can sign in. Set one: ./scripts/server.sh password" >&2
        return
    fi
    local first second
    echo "Choose a password for this server (at least 8 characters). Each phone asks for it once."
    while true; do
        read -rsp "Password: " first || exit 1; echo
        read -rsp "Again: " second || exit 1; echo
        if [ "$first" != "$second" ]; then
            echo "Those aren't the same. Try again."
        elif printf '%s' "$first" | phone_service password; then
            return
        fi
    done
}

how_to_connect() {
    echo "On your phone, open Kotoba, choose 'Connect to a computer or server' and tap this server."
    echo "If it isn't in the list, enter its address:"
    phone_service address </dev/null | sed 's/^/    /' || true
    echo "A firewall on this machine has to allow port $(setting KOTOBA_PHONE_PORT 47800), TCP and UDP (ufw: sudo ufw allow $(setting KOTOBA_PHONE_PORT 47800))."
}

wait_until_up() {
    echo "==> Waiting for Kotoba to answer"
    for _ in $(seq 1 90); do
        if in_container -T api curl -sf http://127.0.0.1:8000/api/health >/dev/null 2>&1 &&
            in_container -T phone node scripts/phone-server.js health >/dev/null 2>&1; then
            return
        fi
        sleep 2
    done
    echo "FAIL: Kotoba didn't come up within 3 minutes. See: ./scripts/server.sh logs" >&2
    exit 1
}

case "${1:-}" in
    up)
        # Made here so they are yours: Docker would make them root's.
        mkdir -p "$DATA/home/Books" "$DATA/backups"
        ./scripts/detect-gpu.sh >/dev/null # the GPU's group ids, in .env
        echo "==> Building (the first time downloads several GB)"
        docker compose build engine-base
        docker compose up -d --build api engine-kokoro phone
        wait_until_up
        library folder /home/kotoba/Books
        has_password || set_password
        echo "Kotoba is running, and starts again by itself."
        how_to_connect
        ;;
    password) set_password ;;
    address) how_to_connect ;;
    phones) phone_service phones ;;
    signout) phone_service signout "${2:-}" ;;
    stats)
        echo "==> Phones"
        phone_service phones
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
    backup)
        name="kotoba-backup-$(date +%Y-%m-%d-%H%M%S).zip"
        library backup "/backups/$name" "${2:-}"
        ls -lh "$DATA/backups/$name"
        ;;
    restore)
        zip="${2:-}"
        [ -f "$zip" ] || { echo "usage: ./scripts/server.sh restore BACKUP.zip" >&2; exit 2; }
        incoming="$DATA/backups/restoring.zip"
        trap 'rm -f "$incoming"' EXIT
        cp -- "$zip" "$incoming"
        library inspect /backups/restoring.zip
        read -rp "Replace everything in this server's library with it? [y/N] " answer
        [[ "$answer" == [yY]* ]] || { echo "Nothing changed."; exit 1; }
        library restore /backups/restoring.zip
        docker compose restart api
        wait_until_up
        library result
        echo "Restored."
        ;;
    logs) docker compose logs -f --tail 100 ;;
    down) docker compose down ;;
    *)
        sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
        exit 2
        ;;
esac
