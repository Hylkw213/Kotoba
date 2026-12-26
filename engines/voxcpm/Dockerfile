# VoxCPM2 (ADR 0038): needs a GPU, so only useful with compose.gpu.yml.
# The desktop app installs the same packages from apps/desktop/runtime/
# (scripts/lock-desktop-runtime.sh): keep in step.
FROM audiobook-engine-base

# voxcpm --no-deps: its declared deps pull in a training stack and a web UI.
# torchaudio is stubbed (engine.py). faster-whisper is the word aligner,
# jieba and fugashi cut Chinese and Japanese into words for it.
# gcc lets torch.compile build its kernels (it runs uncompiled without).
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir \
        einops librosa regex tqdm pydantic huggingface-hub numpy transformers \
        safetensors scipy soundfile "faster-whisper==1.2.1" jieba fugashi unidic-lite \
        fastapi "uvicorn[standard]" python-multipart \
    && pip install --no-cache-dir --no-deps voxcpm==2.0.3

COPY engines/common /app/common
COPY engines/voxcpm /app/engine_voxcpm

ENV ENGINE_MODULE=engine_voxcpm.engine
ENV ENGINE_PORT=8104
ENV PYTHONUNBUFFERED=1
EXPOSE 8104
CMD ["python", "-m", "common.run"]
