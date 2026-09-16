# Hume TADA-1B — experimental reference-clip engine (compose profile
# "experimental"), M6. Unverified on AMD/ROCm per the plan ("smoke test
# only") — see engines/tada/engine.py and PROGRESS.md's M6 section for the
# actual outcome on this hardware.
#
# Notes from the plan's research:
# - `hume-tada==0.1.9` lists `torch<3,>=2.7.0`, `torchaudio` (both already
#   satisfied by the ROCm wheels in the base image) and, critically,
#   `torchvision` (unpinned) in its own dependency metadata — but
#   `torchvision` is never actually imported anywhere in the `tada`
#   package (checked its source directly). Installing normally would let
#   pip pull a `torchvision` release, which typically pins its own
#   `torch==X.Y.*` and could drag in a CUDA build over the ROCm one
#   already installed. Installed `--no-deps` below and only its *actually
#   used* non-torch deps (`transformers`, `descript-audio-codec`) added
#   back by hand — same rationale/pattern as engines/chatterbox and
#   engines/qwen3tts.
# - `ctc-forced-aligner` (facebook/wav2vec2-base-960h, NOT the NC-licensed
#   MMS weights, per `engines/common/align.py`) supplies word timings —
#   TADA's own `tada.modules.aligner` is a *different*, audio-to-text
#   forced aligner used internally by its `Encoder` to build voice-clone
#   prompts, not exposed as post-hoc word timings for generated speech.
#   Same git-master + `--no-deps` install as chatterbox/qwen3tts (needs
#   `build-essential` below to build its pybind11 C++ extension).
# - Model weights (Llama-3.2 backbone) are under the Llama 3.2 Community
#   License, not MIT — see engine.py's `info()`.
FROM audiobook-engine-base

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential git \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
        fastapi "uvicorn[standard]" python-multipart soundfile \
        "transformers>=4.57.1,<5" descript-audio-codec \
    && pip install --no-cache-dir --no-deps \
        "hume-tada==0.1.9" \
    && pip install --no-cache-dir --no-deps \
        "ctc-forced-aligner @ git+https://github.com/MahmoudAshraf97/ctc-forced-aligner.git" \
    && pip install --no-cache-dir uroman nltk Unidecode

COPY engines/common /app/common
COPY engines/tada /app/engine_tada

ENV ENGINE_MODULE=engine_tada.engine
ENV ENGINE_PORT=8104
ENV PYTHONUNBUFFERED=1

EXPOSE 8104

CMD ["python", "-m", "common.run"]
