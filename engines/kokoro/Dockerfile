FROM audiobook-engine-base

RUN pip install --no-cache-dir \
        kokoro==0.9.4 "misaki[en]==0.9.4" \
        soundfile fastapi "uvicorn[standard]" python-multipart

# misaki's English G2P needs spaCy's en_core_web_sm and otherwise
# downloads it on the first /load, into the container's own filesystem:
# once per fresh container (every replica, after every rebuild), and a
# silent first-play failure wherever GitHub is unreachable. Baked in
# here, so the download happens once at build time and fails loudly.
# 3.8.0 matches the spacy 3.8.x that misaki pulls in.
RUN pip install --no-cache-dir \
        https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl

COPY engines/common /app/common
COPY engines/kokoro /app/engine_kokoro

ENV ENGINE_MODULE=engine_kokoro.engine
ENV ENGINE_PORT=8101
ENV PYTHONUNBUFFERED=1

EXPOSE 8101

CMD ["python", "-m", "common.run"]
