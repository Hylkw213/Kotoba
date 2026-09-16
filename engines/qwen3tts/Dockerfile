# Qwen3-TTS-12Hz-1.7B-CustomVoice — high-fidelity preset-voice engine
# (Ryan, Aiden), M6.
#
# Notes from the plan's research (see engines/qwen3tts/engine.py for the
# runtime side of this):
# - `qwen-tts==0.1.1` pins `transformers==4.57.3` and `accelerate==1.12.0`
#   exactly, and lists an *unpinned* `torchaudio` — installed `--no-deps`
#   below and its non-torch dependencies added back by hand (same pattern
#   as engines/chatterbox/Dockerfile) so pip never has a reason to touch
#   the ROCm `torch`/`torchaudio` wheels already baked into the base image.
#   `gradio` (demo-UI only, `qwen_tts.cli.demo`, never imported by the
#   `qwen_tts` package `__init__.py` that engine.py imports) is
#   deliberately skipped, same rationale as chatterbox skipping it.
# - Importing `qwen_tts` unconditionally pulls in its (unused, for the
#   12Hz/CustomVoice path this engine uses) 25Hz-tokenizer module, which in
#   turn imports `sox`/`onnxruntime`/`einops` at module scope — these are
#   hard import-time dependencies even though `synth()` never exercises
#   that code path, so they're installed too.
# - `ctc-forced-aligner` (facebook/wav2vec2-base-960h, NOT the NC-licensed
#   MMS weights, per `engines/common/align.py`) supplies word timings —
#   Qwen3-TTS's `generate_custom_voice()` returns raw audio only. Same
#   git-master + `--no-deps` install as chatterbox (needs `build-essential`
#   below to build its pybind11 C++ extension).
FROM audiobook-engine-base

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential git \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
        fastapi "uvicorn[standard]" python-multipart soundfile \
        "transformers==4.57.3" "accelerate==1.12.0" \
        librosa sox onnxruntime einops \
    && pip install --no-cache-dir --no-deps \
        "qwen-tts==0.1.1" \
    && pip install --no-cache-dir --no-deps \
        "ctc-forced-aligner @ git+https://github.com/MahmoudAshraf97/ctc-forced-aligner.git" \
    && pip install --no-cache-dir uroman nltk Unidecode

COPY engines/common /app/common
COPY engines/qwen3tts /app/engine_qwen3tts

ENV ENGINE_MODULE=engine_qwen3tts.engine
ENV ENGINE_PORT=8103
ENV PYTHONUNBUFFERED=1

EXPOSE 8103

CMD ["python", "-m", "common.run"]
