# Qwen3-TTS-12Hz-1.7B-CustomVoice — high-fidelity preset-voice engine
# (Ryan, Aiden). NOT built/verified in M0 (see plan M6); plausible starting
# point for that milestone.
#
# Notes from the plan's research:
# - `qwen-tts==0.1.1` pins `transformers==4.57.3` — installed explicitly so
#   pip doesn't silently pick a different one.
# - `attn_implementation="sdpa"` (set in engine.py, not here).
# - The base/clone variant is broken on AMD and is not offered.
# - No native timestamps -> needs `ctc-forced-aligner` like Chatterbox.
FROM audiobook-engine-base

RUN pip install --no-cache-dir \
        fastapi "uvicorn[standard]" soundfile python-multipart \
        "transformers==4.57.3" \
        "qwen-tts==0.1.1" \
        ctc-forced-aligner

COPY engines/common /app/common
COPY engines/qwen3tts /app/engine_qwen3tts

ENV ENGINE_MODULE=engine_qwen3tts.engine
ENV ENGINE_PORT=8103
ENV PYTHONUNBUFFERED=1

EXPOSE 8103

CMD ["python", "-m", "common.run"]
