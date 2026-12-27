# Multi-stage: stage 1 builds the React SPA (apps/web), stage 2 is the
# FastAPI app that serves it. Build context is the repo root (see
# docker-compose.yml: `context: .`, `dockerfile: apps/api/Dockerfile`).

# ---- stage 1: build the SPA -------------------------------------------
FROM node:26-slim AS web-build
WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json* ./
RUN npm ci
COPY apps/web/ ./
RUN npm run build

# ---- stage 2: the API + prebuilt SPA -----------------------------------
FROM python:3.12-slim

RUN apt-get update && apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
        ffmpeg \
        tesseract-ocr \
        tesseract-ocr-eng \
        tesseract-ocr-ces tesseract-ocr-dan tesseract-ocr-deu \
        tesseract-ocr-fin tesseract-ocr-fra tesseract-ocr-hin \
        tesseract-ocr-ita tesseract-ocr-kor tesseract-ocr-nld \
        tesseract-ocr-nor tesseract-ocr-pol tesseract-ocr-por \
        tesseract-ocr-ron tesseract-ocr-rus tesseract-ocr-spa \
        tesseract-ocr-swa tesseract-ocr-swe tesseract-ocr-tur \
        tesseract-ocr-ukr \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Layers run from least to most often changed, so editing textpipe's
# source doesn't redo the dependency install and model downloads below.
#
# 1. Dependencies: textpipe's and the api's own, both read from their
#    pyproject.toml, so no list is duplicated here (plain pip, not uv, to
#    keep the install straightforward and cacheable).
#
#    tokenizers is held at uv.lock's version: wtpsplit-lite 0.2.0 doesn't
#    work with newer ones (no Tokenizer.token_to_id).
#
#    lxml is built from source against Debian's shared libxml2/libxslt
#    (MIT) instead of installed as a binary wheel: the manylinux wheel
#    statically links GNU libiconv (LGPL-2.1), which would need relinking
#    provisions to ship; avoiding that keeps the license story simple
#    (ADR 26). Built this way it uses
#    glibc's iconv, dynamically linked like any other program's. The
#    build tools are purged in the same layer (the shared libs are marked
#    manual first so they survive), and the check fails the build if a
#    libiconv symbol ever creeps back into lxml.
COPY packages/textpipe/pyproject.toml /tmp/deps/textpipe.toml
COPY apps/api/pyproject.toml /tmp/deps/api.toml
RUN apt-get update && apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
        gcc libc6-dev pkg-config libxml2-dev libxslt1-dev zlib1g-dev binutils \
    && apt-mark manual $(dpkg-query -W -f '${Package}\n' 'libxml2*' 'libxslt1*' | grep -v -- '-dev$') \
    && python -c "import tomllib; print('\n'.join(d for f in ('textpipe', 'api') for d in tomllib.load(open(f'/tmp/deps/{f}.toml', 'rb'))['project']['dependencies'] if d != 'textpipe'))" \
        > /tmp/deps/requirements.txt \
    && pip install --no-cache-dir --no-binary lxml -r /tmp/deps/requirements.txt \
        "tokenizers==0.23.2" \
    && ! nm -D --defined-only "$(python -c 'import lxml.etree as e; print(e.__file__)')" | grep -qi libiconv \
    && apt-get purge -y --auto-remove gcc libc6-dev pkg-config libxml2-dev libxslt1-dev zlib1g-dev binutils \
    && rm -rf /var/lib/apt/lists/* /tmp/deps \
    && python -c "import lxml.etree"

# 2. Pre-fetch model weights so the container runs fully offline (no cloud
# calls at inference time, per the plan): wtpsplit-lite's `sat-3l-sm`
# (textpipe/sentences.py's primary sentence-splitting backend, cached
# under HF_HOME) and NLTK's `punkt_tab` (its offline fallback). textpipe
# would cache punkt inside its own package directory (see
# `textpipe/sentences.py::_nltk_data_dir`), which would tie this download
# to textpipe's source layer -- so it goes to $NLTK_DATA instead, which
# nltk searches too. HF_HUB_OFFLINE is set only *after* this layer so the
# RUN can still reach the network.
ENV HF_HOME=/opt/hf-cache \
    NLTK_DATA=/opt/nltk_data
RUN python -c "from wtpsplit_lite import SaT; SaT('sat-3l-sm')" \
    && python -c "import nltk; nltk.download('punkt_tab', download_dir='/opt/nltk_data', quiet=True, raise_on_error=True)"
ENV HF_HUB_OFFLINE=1

# 3. textpipe itself (deps already present). The check fails the build if
# textpipe can't find the prefetched punkt data.
COPY packages/textpipe /tmp/textpipe
RUN pip install --no-cache-dir --no-deps /tmp/textpipe && rm -rf /tmp/textpipe \
    && python -c "import nltk, textpipe.sentences; nltk.data.find('tokenizers/punkt_tab')"

COPY LICENSE THIRD_PARTY_NOTICES.md /licenses/
COPY apps/api/app ./app
COPY --from=web-build /web/dist ./static

ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    MODELS_DIR=/models \
    STATIC_DIR=/app/static
EXPOSE 8000

# The published images carry their version (.github/workflows/server-images.yml).
ARG KOTOBA_APP_VERSION=
ENV KOTOBA_APP_VERSION=${KOTOBA_APP_VERSION}

# An open page's event stream never ends by itself: without the limit, a
# restart would wait for it.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "5"]
