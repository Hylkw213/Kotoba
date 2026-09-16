# Chatterbox Turbo — high-fidelity, zero-shot voice cloning engine (M5).
#
# Notes from the plan's research (see engines/chatterbox/engine.py for the
# runtime side of this):
# - Installed from git master (`pip install --no-deps ...`) since the PyPI
#   0.1.7 release forces eager attention, and because it pins torch==2.6.0
#   which would otherwise drag in a CUDA build over the ROCm one already in
#   the base image. Its real (non-torch) dependencies come straight from
#   its pyproject.toml `dependencies` list, installed normally below so
#   their own transitive deps (scipy, tokenizers, huggingface_hub, ...)
#   resolve automatically; `gradio` (demo-UI only, and would drag in its own
#   pinned fastapi/pydantic that could shadow ours) and the multilingual
#   extras `spacy-pkuseg`/`pykakasi` (lazily imported only by the
#   Chinese/Japanese tokenizer path, which Turbo/English never hits) are
#   deliberately skipped.
# - `ctc-forced-aligner` (facebook/wav2vec2-base-960h, NOT the NC-licensed
#   MMS weights, per `engines/common/align.py`) supplies word timings —
#   Chatterbox has no native timestamps. Also git-master + `--no-deps`
#   (its requirements.txt lists a bare, unpinned `torch`/`torchcodec`, and
#   we don't need `torchcodec` at all — `align.py` resamples in-process
#   instead of using the library's ffmpeg-subprocess `load_audio`).
#   Building its pybind11 C++ extension needs a C/C++ toolchain, hence
#   `build-essential` below (not needed by any other engine image).
# - Ships a watermark (Perth) in its output audio; that's expected.
FROM audiobook-engine-base

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential git \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
        fastapi "uvicorn[standard]" python-multipart soundfile \
        "numpy<2" librosa==0.11.0 transformers==5.2.0 safetensors==0.5.3 \
        s3tokenizer diffusers==0.29.0 conformer==0.3.2 \
        pyloudnorm omegaconf \
        "resemble-perth @ git+https://github.com/resemble-ai/Perth.git@master" \
    && pip install --no-cache-dir --no-deps \
        "chatterbox-tts @ git+https://github.com/resemble-ai/chatterbox.git" \
    && pip install --no-cache-dir --no-deps \
        "ctc-forced-aligner @ git+https://github.com/MahmoudAshraf97/ctc-forced-aligner.git" \
    && pip install --no-cache-dir uroman nltk Unidecode

COPY engines/common /app/common
COPY engines/chatterbox /app/engine_chatterbox

ENV ENGINE_MODULE=engine_chatterbox.engine
ENV ENGINE_PORT=8102
ENV PYTHONUNBUFFERED=1

EXPOSE 8102

CMD ["python", "-m", "common.run"]
