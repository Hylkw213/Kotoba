# Shared base for every engines/* image: python3.12 + apt deps + torch.
# All engines FROM this so the torch layer is downloaded/stored once.
# Build with: `just build-base` (== `docker compose build engine-base`), tag
# `audiobook-engine-base`. Avoid `rocm/pytorch` upstream images (10-20 GB).
FROM python:3.12-slim

RUN apt-get update && apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
        espeak-ng \
        ffmpeg \
        libsndfile1 \
        curl \
    && rm -rf /var/lib/apt/lists/*

# TORCH_INDEX_URL picks the wheel variant: the rocm7.2 index (bundles the
# ROCm runtime, several GB; gfx1100/RX 7900 XT/XTX supported out of the box, no
# HSA_OVERRIDE_GFX_VERSION needed) on a ROCm host, or the much smaller
# CPU-only index otherwise. `docker-compose.yml` defaults this build arg to
# the cpu index (safe on any host, including a laptop with only integrated
# graphics); `compose.gpu.yml` overrides it to rocm7.2 — see
# scripts/detect-gpu.sh, which picks between the two compose files and is
# the actual thing deciding which wheel gets pulled. torch==2.14.1
# verified available for cp312 on both indexes on 2026-12-05 (the same
# version the desktop runtime locks, scripts/lock-desktop-runtime.sh). No
# torchaudio: nothing imports it.
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir \
        torch==2.14.1 \
        --index-url "${TORCH_INDEX_URL}"

# MIOpen compiles GPU kernels while it runs, against the system's C++ headers.
# Without them every load fails with only "miopenStatusUnknownError".
RUN case "${TORCH_INDEX_URL}" in *rocm*) \
        apt-get update && apt-get -o Acquire::Retries=5 install -y --no-install-recommends g++ \
        && rm -rf /var/lib/apt/lists/* ;; \
    esac

WORKDIR /app
