# Shared base for every engines/* image: python3.12 + apt deps + ROCm torch.
# All engines FROM this so the ~6GB torch layer is downloaded/stored once.
# Build with: `just build-base` (== `docker compose build engine-base`), tag
# `audiobook-engine-base`. Avoid `rocm/pytorch` upstream images (10-20 GB).
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        espeak-ng \
        ffmpeg \
        libsndfile1 \
        curl \
    && rm -rf /var/lib/apt/lists/*

# torch==2.9.1 / torchaudio==2.9.1 on the rocm6.4 wheel index, as pinned by
# the plan. Verified available for cp312 as of 2026-09 (see README "ROCm
# wheel choice"). The wheels bundle the ROCm 6.4 runtime; gfx1100 (RX 7900
# XT/XTX) is supported out of the box, no HSA_OVERRIDE_GFX_VERSION needed.
RUN pip install --no-cache-dir \
        torch==2.9.1 torchaudio==2.9.1 \
        --index-url https://download.pytorch.org/whl/rocm6.4

WORKDIR /app
