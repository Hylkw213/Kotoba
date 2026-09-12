# Hume TADA-1B — experimental reference-clip engine (compose profile
# "experimental"). NOT built/verified in M0 (see plan M6); this Dockerfile
# is a plausible starting point, unverified on AMD per the plan's research
# ("smoke test only").
FROM audiobook-engine-base

RUN pip install --no-cache-dir \
        fastapi "uvicorn[standard]" soundfile python-multipart \
        "hume-tada==0.1.9" \
        ctc-forced-aligner

COPY engines/common /app/common
COPY engines/tada /app/engine_tada

ENV ENGINE_MODULE=engine_tada.engine
ENV ENGINE_PORT=8104
ENV PYTHONUNBUFFERED=1

EXPOSE 8104

CMD ["python", "-m", "common.run"]
