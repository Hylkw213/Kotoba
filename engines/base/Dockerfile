# Shared base for every engines/* image: python3.12 + apt deps + torch.
# All engines FROM this so the torch layer is downloaded/stored once.
# Build with: `just build-base` (== `docker compose build engine-base`), tag
# `audiobook-engine-base`. Avoid `rocm/pytorch` upstream images (10-20 GB).
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        espeak-ng \
        ffmpeg \
        libsndfile1 \
        curl \
    && rm -rf /var/lib/apt/lists/*

# TORCH_INDEX_URL picks the wheel variant: the rocm6.4 index (bundles the
# ~4.4 GB ROCm runtime; gfx1100/RX 7900 XT/XTX supported out of the box, no
# HSA_OVERRIDE_GFX_VERSION needed) on a ROCm host, or the much smaller
# CPU-only index otherwise. `docker-compose.yml` defaults this build arg to
# the cpu index (safe on any host, including a laptop with only integrated
# graphics); `compose.gpu.yml` overrides it to rocm6.4 — see
# scripts/detect-gpu.sh, which picks between the two compose files and is
# the actual thing deciding which wheel gets pulled. torch==2.9.1 /
# torchaudio==2.9.1 verified available for cp312 on both indexes as of
# 2026-09 (see README "ROCm wheel choice").
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir \
        torch==2.9.1 torchaudio==2.9.1 \
        --index-url "${TORCH_INDEX_URL}"

WORKDIR /app
