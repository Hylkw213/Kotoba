# Zonos 3 (ADR 0038). The desktop app installs the same packages from
# apps/desktop/runtime/ (scripts/lock-desktop-runtime.sh): keep in step.
FROM audiobook-engine-base

# The model's own code comes with its weights (trust_remote_code); it needs
# zyphra-textnorm and transformers. faster-whisper is the word aligner,
# jieba and fugashi cut Chinese and Japanese into words for it.
RUN pip install --no-cache-dir \
        "zyphra-textnorm==0.3.2" huggingface-hub numpy transformers safetensors \
        scipy soundfile "faster-whisper==1.2.1" jieba fugashi unidic-lite \
        fastapi "uvicorn[standard]" python-multipart

COPY engines/common /app/common
COPY engines/zonos /app/engine_zonos

ENV ENGINE_MODULE=engine_zonos.engine
ENV ENGINE_PORT=8103
ENV PYTHONUNBUFFERED=1
EXPOSE 8103
CMD ["python", "-m", "common.run"]
