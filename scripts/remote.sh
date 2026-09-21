#!/usr/bin/env bash
# Run a just recipe on the Kotoba server (arch-server: 16 cores, RX 7900,
# ROCm) against a snapshot of THIS working tree -- the laptop is only an
# editor; tests, smoke runs, engine contract checks and anything that needs
# the GPU or real CPU time run there.
#
#   ./scripts/remote.sh test              # full test suite on the server
#   ./scripts/remote.sh contract http://localhost:8102   # recipe args pass through
#   ./scripts/remote.sh contract          # engine contract test vs. the server's kokoro
#   ./scripts/remote.sh --shell           # interactive shell in the dev checkout
#   ./scripts/remote.sh --sync            # just sync, run nothing
#
# How it works:
#   1. The working tree (tracked + untracked files, .gitignore respected --
#      so uncommitted edits ARE included, node_modules/.venv/data are NOT)
#      is mirrored to a *separate* dev checkout on the server,
#      ~/aldea/Kotoba-dev, never the deployed ~/aldea/Kotoba (that one is
#      only ever updated by scripts/deploy.sh from committed main).
#   2. First time: deps are bootstrapped there (uv handles python on demand;
#      `npm ci` for apps/web).
#   3. `just <recipe>` runs there over ssh, output streamed back, exit code
#      preserved.
#
# Don't run `up`/`dev`/`smoke` this way while the production stack is up on
# the same box: both bind 127.0.0.1:8000/8101. `just deploy` is the path
# for the real stack.
#
# Overridable via env:
#   KOTOBA_SERVER          ssh host                      (default you@build-host)
#   KOTOBA_SERVER_DEV_DIR  dev checkout, rel. to $HOME   (default aldea/Kotoba-dev)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

SERVER="${KOTOBA_SERVER:-you@build-host}"
DEV_DIR="${KOTOBA_SERVER_DEV_DIR:-aldea/Kotoba-dev}"

MODE=run
case "${1:-}" in
    -h|--help|"")
        sed -n '2,31p' "$0"
        exit 0
        ;;
    --shell) MODE=shell; shift ;;
    --sync) MODE=sync; shift ;;
esac

ssh_server() { ssh -o BatchMode=yes -o ConnectTimeout=5 "$SERVER" "$@"; }

if ! ssh_server true; then
    echo "FAIL: cannot reach $SERVER over ssh (off? \`just deploy -- --wake\` wakes it)" >&2
    exit 1
fi

echo "==> syncing working tree -> $SERVER:$DEV_DIR"
ssh_server "mkdir -p '$DEV_DIR'"
if command -v rsync >/dev/null && ssh_server "command -v rsync >/dev/null"; then
    # `:- .gitignore` applies every .gitignore as an exclude filter, at
    # every directory level; --delete keeps the mirror exact (a file
    # removed here disappears there). .git itself is included so
    # `git describe`/blame work on the server too.
    rsync -a --delete --filter=':- .gitignore' --info=stats1 ./ "$SERVER:$DEV_DIR/" | grep -E '^(Number of (regular files transferred|deleted files)|Total transferred)' || true
else
    # No rsync on one side: tar the same file set over ssh. Can't delete
    # stale files on the server this way -- install rsync there
    # (`sudo pacman -S rsync`) for an exact mirror.
    echo "    (no rsync -- tar snapshot, stale files on the server are not removed)"
    git ls-files -co --exclude-standard -z | tar --null -T - -cf - .git \
        | ssh_server "tar xf - -C '$DEV_DIR'"
fi

if [ "$MODE" = sync ]; then
    exit 0
fi

# One-time bootstrap on the server. uv creates each project's .venv on
# demand (`uv run` in the recipes), so only the npm side needs a step.
# shellcheck disable=SC2016
ssh_server "cd '$DEV_DIR' && if [ -f apps/web/package.json ] && [ ! -d apps/web/node_modules ]; then
    command -v npm >/dev/null || { echo 'FAIL: npm missing on the server -- sudo pacman -S nodejs npm' >&2; exit 1; }
    echo '==> bootstrapping apps/web (npm ci)'; (cd apps/web && npm ci --no-audit --no-fund >/dev/null)
fi
for tool in ffmpeg node; do command -v \$tool >/dev/null || echo \"WARN: \$tool missing on the server -- tests needing it will skip/fail (sudo pacman -S ffmpeg nodejs npm)\" >&2; done"

if [ "$MODE" = shell ]; then
    exec ssh -t "$SERVER" "cd '$DEV_DIR' && exec \$SHELL -l"
fi

echo "==> just $* (on $SERVER in ~/$DEV_DIR)"
# -t so pytest/vitest keep their colours and Ctrl-C reaches the remote run.
# `printf %q` keeps recipe args with spaces/quotes intact through ssh.
args=$(printf ' %q' "$@")
exec ssh -t "$SERVER" "cd '$DEV_DIR' && just$args"
