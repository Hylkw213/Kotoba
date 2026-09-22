# Multi-stage: stage 1 builds the React SPA (apps/web), stage 2 is the
# FastAPI app that serves it. Build context is the repo root (see
# docker-compose.yml: `context: .`, `dockerfile: apps/api/Dockerfile`).

# ---- stage 1: build the SPA -------------------------------------------
FROM node:26-slim AS web-build
WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json* ./
RUN npm ci
COPY apps/web/ ./
# VITE_MOBILE=1 includes the mobile shell (src/main.tsx's guarded dynamic
# import of mobile/entry.ts) in the built bundle -- without it here, the
# deployed image dead-code-eliminates the whole mobile/offline machinery
# and a phone gets the desktop-only app with no service worker, no
# offline caching, nothing to install to the home screen. The flag only
# widens what's INCLUDED in the bundle; entry.ts's decideShell() still
# picks "desktop" at runtime for a normal desktop browser (coarse-pointer
# + narrow-viewport / installed-PWA / explicit-choice gating happens at
# runtime, not at build time), so desktop behavior is unchanged by this.
ENV VITE_MOBILE=1
RUN npm run build

# ---- stage 2: the API + prebuilt SPA -----------------------------------
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        tesseract-ocr \
        tesseract-ocr-eng \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# textpipe first (its own deps: pymupdf4llm, wtpsplit-lite, nltk, ...),
# then the api's own runtime deps (kept in sync with pyproject.toml's
# [project.dependencies] — no [tool.uv] here since the image uses plain
# pip, not uv, to keep the install straightforward and cacheable).
COPY packages/textpipe /tmp/textpipe
RUN pip install --no-cache-dir /tmp/textpipe && rm -rf /tmp/textpipe

RUN pip install --no-cache-dir \
        "fastapi>=0.115" "uvicorn[standard]>=0.30" "aiosqlite>=0.20" \
        "pydantic>=2.9" "httpx>=0.27" "pyyaml>=6.0" "python-multipart>=0.0.9"

# Pre-fetch model weights so the container runs fully offline (no cloud
# calls at inference time, per the plan): wtpsplit-lite's `sat-3l-sm`
# (textpipe/sentences.py's primary sentence-splitting backend, cached
# under HF_HOME) and NLTK's `punkt_tab` (its offline fallback, cached by
# textpipe under its own package directory — see
# `textpipe/sentences.py::_NLTK_DATA_DIR`). HF_HUB_OFFLINE is set only
# *after* the prefetch layer so this RUN can still reach the network.
ENV HF_HOME=/opt/hf-cache
RUN python -c "from wtpsplit_lite import SaT; SaT('sat-3l-sm')" \
    && python -c "from textpipe.sentences import _load_punkt; _load_punkt()"
ENV HF_HUB_OFFLINE=1

COPY apps/api/app ./app
COPY --from=web-build /web/dist ./static

ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    MODELS_DIR=/models \
    STATIC_DIR=/app/static
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
