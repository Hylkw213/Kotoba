# BASE_IMAGE lets scripts/release-images.sh point this at one of two
# locally-built engine-base tags (cpu vs. rocm6.4 torch wheel — see that
# script and engines/base/Dockerfile) while leaving the dev/compose flow
# (`just up`, docker-compose.yml, no build-arg passed) building from the
# plain `audiobook-engine-base` it always has.
ARG BASE_IMAGE=audiobook-engine-base
FROM ${BASE_IMAGE}

RUN pip install --no-cache-dir \
        kokoro==0.9.4 "misaki[en]==0.9.4" \
        soundfile fastapi "uvicorn[standard]" python-multipart

# misaki's English G2P needs spaCy's en_core_web_sm and otherwise
# downloads it on the first /load, into the container's own filesystem:
# once per fresh container (after every rebuild), and a
# silent first-play failure wherever GitHub is unreachable. Baked in
# here, so the download happens once at build time and fails loudly.
# 3.8.0 matches the spacy 3.8.x that misaki pulls in.
RUN pip install --no-cache-dir \
        https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl

# Kotoba's license and the third-party notices, at a fixed path in every
# published image (THIRD_PARTY_NOTICES.md says where to find them).
COPY LICENSE THIRD_PARTY_NOTICES.md /licenses/

COPY engines/common /app/common
COPY engines/kokoro /app/engine_kokoro

# KOTOBA_VERSION is unset (blank) for a plain dev/compose build; only
# scripts/release-images.sh passes a real version. Links the GHCR package
# back to the repo it was built from.
ARG KOTOBA_VERSION=""
LABEL org.opencontainers.image.source="https://github.com/Hylkw213/Kotoba" \
      org.opencontainers.image.version="${KOTOBA_VERSION}" \
      org.opencontainers.image.description="Kotoba Kokoro TTS engine"

ENV ENGINE_MODULE=engine_kokoro.engine
ENV ENGINE_PORT=8101
ENV PYTHONUNBUFFERED=1

EXPOSE 8101

CMD ["python", "-m", "common.run"]
