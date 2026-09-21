#!/usr/bin/env bash
# Sync the ebook library folder between this laptop and the Kotoba server.
#
# The Library tab imports books from a folder on the *server's* filesystem
# (the api container bind-mounts the server's $HOME read-only, see README
# "Library folder"), while the books themselves — and their KOReader `.sdr`
# sidecars — live on the laptop. This keeps the two copies identical:
#
#   ./scripts/library-sync.sh push   # laptop -> server  (run before `just up` there)
#   ./scripts/library-sync.sh pull   # server -> laptop  (run before shutting the server down)
#
# Semantics: newer file wins, nothing is ever deleted on either side. Uses
# `rsync -au` when the server has rsync, else falls back to a `tar
# --keep-newer-files` pipe over ssh (same "newer wins, no deletes" rule,
# just less incremental). Both are safe to re-run.
#
# Called by scripts/deploy.sh (push) and scripts/server-down.sh (pull).
#
# Overridable via env:
#   KOTOBA_SERVER              ssh host                      (default you@build-host)
#   KOTOBA_LIBRARY_DIR         laptop folder                 (default ~/aldea/library)
#   KOTOBA_SERVER_LIBRARY_DIR  server folder, rel. to $HOME  (default aldea/library)
set -euo pipefail

SERVER="${KOTOBA_SERVER:-you@build-host}"
LOCAL_DIR="${KOTOBA_LIBRARY_DIR:-$HOME/aldea/library}"
REMOTE_DIR="${KOTOBA_SERVER_LIBRARY_DIR:-aldea/library}"

DIRECTION="${1:-}"
case "$DIRECTION" in
    push|pull) ;;
    -h|--help|"")
        sed -n '2,23p' "$0"
        exit 0
        ;;
    *)
        echo "unknown arg: $DIRECTION (push|pull, --help for usage)" >&2
        exit 1
        ;;
esac

ssh_server() { ssh -o BatchMode=yes -o ConnectTimeout=5 "$SERVER" "$@"; }

if [ ! -d "$LOCAL_DIR" ]; then
    echo "FAIL: local library folder not found: $LOCAL_DIR (set KOTOBA_LIBRARY_DIR)" >&2
    exit 1
fi
if ! ssh_server true; then
    echo "FAIL: cannot reach $SERVER over ssh" >&2
    exit 1
fi
ssh_server "mkdir -p '$REMOTE_DIR'"

count() { find "$1" -type f | wc -l; }
remote_count() { ssh_server "find '$REMOTE_DIR' -type f | wc -l"; }

if ssh_server "command -v rsync >/dev/null"; then
    # -a keeps mtimes (needed for "newer wins"), -u skips files that are
    # newer on the receiving side, no --delete on purpose.
    if [ "$DIRECTION" = push ]; then
        echo "==> rsync laptop -> $SERVER:$REMOTE_DIR"
        rsync -au --info=stats1 "$LOCAL_DIR/" "$SERVER:$REMOTE_DIR/"
    else
        echo "==> rsync $SERVER:$REMOTE_DIR -> laptop"
        rsync -au --info=stats1 "$SERVER:$REMOTE_DIR/" "$LOCAL_DIR/"
    fi
else
    # tar fallback: streams the whole folder (a few hundred MB — fine on the
    # LAN/tailnet); --keep-newer-files on the receiving side gives the same
    # newer-wins rule (it reports each skipped file). Only regular files go
    # into the archive: with directory entries GNU tar logs an "Unexpected
    # inconsistency when making directory" for every dir that already
    # exists and exits non-zero. Install rsync on the server to make this
    # incremental:  ssh -t $SERVER sudo pacman -S rsync
    ERRLOG=$(mktemp)
    trap 'rm -f "$ERRLOG"' EXIT
    # tar prints one "Current 'x' is newer or same age" line per skipped
    # file — summarise those, show anything else verbatim.
    report_skips() {
        local skipped
        skipped=$(grep -c 'is newer or same age' "$ERRLOG" || true)
        grep -v 'is newer or same age' "$ERRLOG" >&2 || true
        echo "==> $skipped unchanged file(s) skipped"
    }
    echo "(server has no rsync — using tar pipe; \`sudo pacman -S rsync\` there to speed this up)"
    if [ "$DIRECTION" = push ]; then
        echo "==> tar laptop -> $SERVER:$REMOTE_DIR"
        (cd "$LOCAL_DIR" && find . -type f -print0 | tar cf - --null -T -) \
            | ssh_server "tar xf - --keep-newer-files -C '$REMOTE_DIR'" 2>"$ERRLOG"
        report_skips
    else
        echo "==> tar $SERVER:$REMOTE_DIR -> laptop"
        ssh_server "cd '$REMOTE_DIR' && find . -type f -print0 | tar cf - --null -T -" \
            | tar xf - --keep-newer-files -C "$LOCAL_DIR" 2>"$ERRLOG"
        report_skips
    fi
fi

echo "==> laptop: $(count "$LOCAL_DIR") files in $LOCAL_DIR"
echo "==> server: $(remote_count) files in $SERVER:$REMOTE_DIR"
