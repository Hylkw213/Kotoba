#!/usr/bin/env bash
# Preflight check: is this host ready to run Kotoba? `just doctor`, and
# the first thing `just up` (scripts/up.sh) does.
#
# Prints one line per check -- "ok", "warn" (it'll run, but read this) or
# "FAIL" (it won't run until you fix this) -- and exits 1 if anything
# failed. Changes nothing on the host.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

FAILED=0
if [ -t 1 ]; then G=$'\033[32m' Y=$'\033[33m' R=$'\033[31m' N=$'\033[0m'; else G= Y= R= N=; fi
ok()   { printf '  %sok%s    %s\n' "$G" "$N" "$1"; }
warn() { printf '  %swarn%s  %s\n' "$Y" "$N" "$1"; if [ -n "${2:-}" ]; then printf '        -> %s\n' "$2"; fi; }
fail() { printf '  %sFAIL%s  %s\n' "$R" "$N" "$1"; if [ -n "${2:-}" ]; then printf '        -> %s\n' "$2"; fi; FAILED=1; }

echo "==> Checking this host can run Kotoba"

# --- Docker ---------------------------------------------------------------
if ! command -v docker >/dev/null 2>&1; then
    fail "docker is not installed" "install Docker Engine: https://docs.docker.com/engine/install/"
else
    ok "docker installed ($(docker --version | sed 's/^Docker version //; s/,.*//'))"
    if ! docker info >/dev/null 2>&1; then
        if [ -S /var/run/docker.sock ] && ! id -nG | grep -qw docker; then
            fail "can't talk to the Docker daemon (you're not in the docker group)" \
                "sudo usermod -aG docker \$USER, then log out and back in (or run: newgrp docker)"
        elif [ -S /var/run/docker.sock ]; then
            fail "can't talk to the Docker daemon" \
                "in the docker group but this shell predates it: log out and back in, or run: newgrp docker"
        else
            fail "the Docker daemon isn't running" "sudo systemctl enable --now docker"
        fi
    else
        ok "Docker daemon reachable without sudo"
    fi
    if docker compose version >/dev/null 2>&1; then
        ok "docker compose v2 ($(docker compose version --short 2>/dev/null))"
    else
        fail "docker compose v2 plugin missing" "install the docker-compose plugin (Arch: docker-compose, Debian/Ubuntu: docker-compose-plugin)"
    fi
    if ! docker buildx version >/dev/null 2>&1; then
        warn "docker buildx missing (compose builds fall back to the legacy builder, slower)" \
            "install it (Arch: docker-buildx, Debian/Ubuntu: docker-buildx-plugin)"
    fi
fi

command -v curl >/dev/null 2>&1 && ok "curl installed" || fail "curl is not installed" "install curl (used to wait for the app to come up)"

# --- GPU ------------------------------------------------------------------
GPU=0
if [ -e /dev/kfd ]; then
    GPU=1
    ok "AMD ROCm GPU detected (/dev/kfd) -- engines will use it"
    if [ ! -d /dev/dri ]; then
        fail "/dev/kfd exists but /dev/dri doesn't" "check the amdgpu kernel driver is loaded"
    fi
elif command -v nvidia-smi >/dev/null 2>&1; then
    warn "NVIDIA GPU found, but only AMD ROCm is supported -- engines will run on CPU (slow)"
else
    warn "no ROCm GPU (/dev/kfd missing) -- engines will run on CPU" \
        "fine for trying it out with Kokoro; expect slower-than-realtime synthesis on weak CPUs"
fi

# --- Resources ------------------------------------------------------------
if command -v docker >/dev/null 2>&1 && docker image inspect audiobook-engine-base >/dev/null 2>&1; then
    ok "base image already built (no big download needed)"
else
    # First build: ~21 GB base image on ROCm (torch + bundled ROCm
    # runtime), a few GB on CPU; plus the api/kokoro images and weights.
    NEED_GB=$([ "$GPU" = 1 ] && echo 30 || echo 10)
    ROOT_DIR=$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)
    [ -e "$ROOT_DIR" ] || ROOT_DIR=/
    FREE_GB=$(df -P -BG "$ROOT_DIR" 2>/dev/null | awk 'NR==2 {gsub("G","",$4); print $4}')
    if [ -n "$FREE_GB" ] && [ "$FREE_GB" -lt "$NEED_GB" ]; then
        warn "only ${FREE_GB} GB free for Docker ($ROOT_DIR); the first build needs about ${NEED_GB} GB"
    elif [ -n "$FREE_GB" ]; then
        ok "${FREE_GB} GB free for Docker images (first build needs about ${NEED_GB} GB)"
    fi
fi

MEM_GB=$(awk '/MemTotal/ {printf "%d", $2/1024/1024}' /proc/meminfo 2>/dev/null || echo "")
if [ -n "$MEM_GB" ] && [ "$MEM_GB" -lt 8 ]; then
    warn "${MEM_GB} GB RAM -- 8 GB+ recommended"
elif [ -n "$MEM_GB" ]; then
    ok "${MEM_GB} GB RAM"
fi

# --- Ports ----------------------------------------------------------------
# Only a problem if something other than our own containers holds them.
if command -v ss >/dev/null 2>&1 && ! docker compose ps -q api 2>/dev/null | grep -q .; then
    for port in 8000 8101; do
        if ss -ltnH "sport = :$port" 2>/dev/null | grep -q .; then
            warn "port $port is already in use on this host" "stop whatever is listening there (ss -ltnp 'sport = :$port')"
        fi
    done
fi

# --- Network --------------------------------------------------------------
# Image builds pull from PyPI, download.pytorch.org and GitHub (spaCy's
# model); the first playback pulls Kokoro's weights from Hugging Face's
# CDN. Some VPNs and firewalls reset connections to one of these while
# the rest of the web works, and that surfaces much later as a build
# error or a voice that never loads. Each probe fetches 1 byte.
if command -v curl >/dev/null 2>&1; then
    probe() {  # probe LABEL URL
        if curl -sfL -r 0-0 --max-time 15 -o /dev/null "$2" 2>/dev/null; then
            ok "can reach $1"
        else
            warn "can't reach $1 ($2)" "a VPN or firewall is the usual cause; try without it, or on another network"
        fi
    }
    probe "PyPI" https://pypi.org/simple/pip/
    probe "GitHub downloads" https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl
    if [ ! -d models/hf/hub/models--hexgrad--Kokoro-82M ] || [ ! -d models/hf/hub/models--onnx-community--Kokoro-82M-v1.0-ONNX-timestamped ]; then
        probe "Hugging Face (voice model download)" https://huggingface.co/hexgrad/Kokoro-82M/resolve/main/kokoro-v1_0.pth
    fi
fi

if [ "$FAILED" = 1 ]; then
    echo "==> Fix the FAIL items above, then re-run: just doctor"
    exit 1
fi
echo "==> Ready."
