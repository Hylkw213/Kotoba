#!/usr/bin/env bash
# Kotoba installer.
#
#     curl -fsSL https://raw.githubusercontent.com/Hylkw213/Kotoba/main/install.sh | bash
#
# or, from inside a clone (also the way in while the repo is private):
#
#     ./install.sh
#
# On Arch Linux: installs Docker, Compose, Buildx, just and git with pacman
# (only what's missing), enables Docker and adds you to the docker group,
# clones Kotoba (or updates an existing clone), then builds and starts it
# with scripts/up.sh. Other distros: install Docker Engine, the Compose v2
# plugin, just and git yourself; the script then does the rest.
#
# Safe to re-run: it's also the update command.
#
# Overridable via env:
#   KOTOBA_DIR     where to clone           (default ~/Kotoba)
#   KOTOBA_REPO    git URL to clone from    (default the GitHub repo)
#   KOTOBA_BRANCH  branch to check out      (default main)
#   KOTOBA_NO_START=1   set everything up but don't build/start
set -euo pipefail

# Everything lives in main(), called on the last line, so a download that
# gets cut off halfway runs nothing at all.
main() {
    local dir="${KOTOBA_DIR:-$HOME/Kotoba}"
    # Run as ./install.sh from inside a clone: install that clone.
    local here=""
    if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
        here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    fi
    if [ -z "${KOTOBA_DIR:-}" ] && [ -n "$here" ] && [ -f "$here/justfile" ] && [ -f "$here/scripts/up.sh" ]; then
        dir="$here"
    fi
    local repo="${KOTOBA_REPO:-https://github.com/Hylkw213/Kotoba.git}"
    local branch="${KOTOBA_BRANCH:-main}"

    say "Installing Kotoba into $dir"

    [ "$(uname -s)" = Linux ] || die "Kotoba runs on Linux only."
    [ "$(id -u)" != 0 ] || die "run this as your normal user, not root (it uses sudo where needed)."

    install_packages
    setup_docker

    if [ -d "$dir/.git" ]; then
        say "Updating the existing clone in $dir"
        git -C "$dir" pull --ff-only
    elif [ -e "$dir" ]; then
        die "$dir exists and isn't a Kotoba clone; move it away or set KOTOBA_DIR."
    else
        say "Cloning $repo"
        # No credential prompt: fail fast, then try ssh (works for people
        # with access while the repo is private).
        if ! GIT_TERMINAL_PROMPT=0 git clone --branch "$branch" "$repo" "$dir"; then
            local ssh_repo="${repo/https:\/\/github.com\//git@github.com:}"
            [ "$ssh_repo" != "$repo" ] || die "couldn't clone $repo"
            say "HTTPS clone refused, trying $ssh_repo"
            git clone --branch "$branch" "$ssh_repo" "$dir" \
                || die "couldn't clone Kotoba. If the repo is private, you need access and an ssh key on GitHub."
        fi
    fi

    if [ -n "${KOTOBA_NO_START:-}" ]; then
        say "Done. Start it with: cd $dir && just up"
        return
    fi

    say "Building and starting Kotoba (the first build takes 10-30 minutes)"
    if docker info >/dev/null 2>&1; then
        (cd "$dir" && ./scripts/up.sh)
    else
        # Just added to the docker group: this shell doesn't have it yet,
        # but a fresh group session via sg does.
        sg docker -c "cd '$dir' && ./scripts/up.sh"
    fi

    cat <<EOF

  Kotoba is installed in $dir
  Open http://localhost:8000

  cd $dir && just up      start
  cd $dir && just down    stop
  re-run this installer   update

EOF
}

install_packages() {
    local need=() cmd pkg
    # command -> Arch package
    for pair in docker:docker git:git just:just curl:curl; do
        cmd=${pair%%:*} pkg=${pair#*:}
        command -v "$cmd" >/dev/null 2>&1 || need+=("$pkg")
    done
    if command -v docker >/dev/null 2>&1; then
        docker compose version >/dev/null 2>&1 || need+=(docker-compose)
        docker buildx version >/dev/null 2>&1 || need+=(docker-buildx)
    else
        need+=(docker-compose docker-buildx)
    fi
    [ "${#need[@]}" -eq 0 ] && return

    if command -v pacman >/dev/null 2>&1; then
        say "Installing with pacman: ${need[*]}"
        sudo pacman -S --needed --noconfirm "${need[@]}"
    else
        die "missing: ${need[*]}. This installer only installs packages on Arch;
       install Docker Engine + the Compose v2 plugin (https://docs.docker.com/engine/install/),
       just and git with your package manager, then re-run it."
    fi
}

setup_docker() {
    if ! docker info >/dev/null 2>&1 && ! sudo docker info >/dev/null 2>&1; then
        say "Starting Docker"
        sudo systemctl enable --now docker
    fi
    if ! id -nG "$USER" | tr ' ' '\n' | grep -qx docker && ! getent group docker | grep -qE "[:,]$USER(,|$)"; then
        say "Adding $USER to the docker group (takes effect in new logins)"
        sudo usermod -aG docker "$USER"
    fi
}

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

main "$@"
