#!/usr/bin/env bash
# Update the installed desktop app to the latest committed version: one
# command, safe to run from any checkout and with uncommitted work around.
#
#     ./scripts/update-app.sh                 # latest origin/main
#     ./scripts/update-app.sh native-desktop  # any branch, tag or commit
#     ./scripts/update-app.sh --force         # rebuild even if already installed
#     ./scripts/update-app.sh --no-install    # build the package only
#
# Unlike install-app.sh, which packages whatever is in the working tree,
# this builds a clean, committed version:
#   1. `git fetch origin`, then check the ref out (detached) in a build
#      checkout of its own, ~/.cache/kotoba-build/checkout -- a git
#      worktree of this repo, kept between runs so node_modules and npm's
#      cache make the next build fast.
#   2. Nothing to do when that commit is already the installed one
#      (~/.cache/kotoba-build/installed records it).
#   3. If Kotoba is open, close it (the same clean stop as closing its
#      window) and reopen it once the new version is installed.
#   4. Build and install with that version's own scripts/install-app.sh.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/kotoba-build"
CHECKOUT="$BUILD_DIR/checkout"
STAMP="$BUILD_DIR/installed"
APP_BIN=/opt/Kotoba/kotoba-audiobooks

REF=origin/main
FORCE=0
INSTALL=1
while [ $# -gt 0 ]; do
    case "$1" in
        --force) FORCE=1 ;;
        --no-install) INSTALL=0 ;;
        -h|--help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
        *) REF="$1" ;;
    esac
    shift
done

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

git() { command git -C "$REPO_ROOT" "$@"; }

say "Fetching origin"
git fetch --quiet origin || say "fetch failed (offline?), using what's here"
COMMIT=$(git rev-parse --verify --quiet "$REF^{commit}") || die "unknown ref: $REF"
SUBJECT=$(git log -1 --format='%h %s' "$COMMIT")

if [ "$INSTALL" = 1 ] && [ "$FORCE" = 0 ] && [ "$(cat "$STAMP" 2>/dev/null)" = "$COMMIT" ] \
    && pacman -Q kotoba-audiobooks >/dev/null 2>&1; then
    say "Already installed: $SUBJECT (--force rebuilds it)"
    exit 0
fi

say "Checking out $REF ($SUBJECT) in $CHECKOUT"
mkdir -p "$BUILD_DIR"
if [ ! -e "$CHECKOUT/.git" ]; then
    git worktree prune
    git worktree add --detach "$CHECKOUT" "$COMMIT" >/dev/null
else
    command git -C "$CHECKOUT" checkout --quiet --detach --force "$COMMIT"
    # Untracked leftovers only; ignored dirs (node_modules, dist,
    # resources) stay, the build regenerates what it needs.
    command git -C "$CHECKOUT" clean -fdq
fi

# The Electron main process: $APP_BIN without --type= (that's its zygote
# and renderers). SIGTERM is the app's own "close the window" path, which
# stops the api and engine before it exits.
app_pid() {
    local pid
    for pid in $(pgrep -f "^$APP_BIN" || true); do
        tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null | grep -q -- '--type=' || { echo "$pid"; return; }
    done
}

if [ "$INSTALL" = 0 ]; then
    "$CHECKOUT/scripts/install-app.sh" --no-install
    exit 0
fi

REOPEN=0
pid=$(app_pid)
if [ -n "$pid" ]; then
    say "Closing Kotoba (it reopens after the update)"
    REOPEN=1
    kill -TERM "$pid"
    for _ in $(seq 60); do
        [ -z "$(app_pid)" ] && ! pgrep -f '/kotoba/runtime/venv-' >/dev/null && break
        sleep 0.5
    done
    [ -z "$(app_pid)" ] || die "Kotoba didn't close within 30 s; close it yourself and re-run"
fi

"$CHECKOUT/scripts/install-app.sh"
echo "$COMMIT" >"$STAMP"
say "Installed $SUBJECT"

if [ "$REOPEN" = 1 ]; then
    say "Reopening Kotoba"
    setsid -f "$APP_BIN" >/dev/null 2>&1 </dev/null
fi
