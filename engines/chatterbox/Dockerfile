# Chatterbox Turbo / Multilingual v3 — high-fidelity, zero-shot voice
# cloning engine. NOT built/verified in M0 (see plan M5); this Dockerfile is
# a plausible starting point for that milestone.
#
# Notes from the plan's research:
# - Install from git master (`pip install --no-deps ...`) since the PyPI
#   0.1.7 release forces eager attention; dependencies besides torch/
#   torchaudio (already in the base image) are installed manually here.
# - Needs `ctc-forced-aligner` (facebook/wav2vec2-base-960h, NOT the
#   NC-licensed MMS weights) for word timings — Chatterbox has no native
#   timestamps.
# - Ships a watermark (Perth) in its output audio; that's expected.
FROM audiobook-engine-base

RUN pip install --no-cache-dir \
        fastapi "uvicorn[standard]" soundfile \
        transformers safetensors librosa \
    && pip install --no-cache-dir --no-deps \
        "chatterbox-tts @ git+https://github.com/resemble-ai/chatterbox.git" \
    && pip install --no-cache-dir ctc-forced-aligner

COPY engines/common /app/common
COPY engines/chatterbox /app/engine_chatterbox

ENV ENGINE_MODULE=engine_chatterbox.engine
ENV ENGINE_PORT=8102
ENV PYTHONUNBUFFERED=1

EXPOSE 8102

CMD ["python", "-m", "common.run"]
