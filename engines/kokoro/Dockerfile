FROM audiobook-engine-base

RUN pip install --no-cache-dir \
        kokoro==0.9.4 "misaki[en]==0.9.4" \
        soundfile fastapi "uvicorn[standard]"

COPY engines/common /app/common
COPY engines/kokoro /app/kokoro

ENV ENGINE_MODULE=kokoro.engine
ENV ENGINE_PORT=8101
ENV PYTHONUNBUFFERED=1

EXPOSE 8101

CMD ["python", "-m", "common.run"]
