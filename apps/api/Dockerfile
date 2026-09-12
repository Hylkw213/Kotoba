# M0: no node/frontend build stage yet — apps/web doesn't exist until M2.
# We serve a placeholder static/index.html instead. Once apps/web lands,
# add a `node:*-slim` build stage here that runs `npm run build` and copies
# its output into ./static (see plan's "Compose services" table).
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        tesseract-ocr \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies mirror apps/api/pyproject.toml's [project.dependencies] —
# keep the two in sync. (The project itself isn't pip-installed: uvicorn
# imports `app.main:app` via its cwd-relative sys.path insertion.)
RUN pip install --no-cache-dir \
        "fastapi>=0.115" "uvicorn[standard]>=0.30" "aiosqlite>=0.20" \
        "pydantic>=2.9" "httpx>=0.27" "pyyaml>=6.0"

COPY apps/api/app ./app
COPY apps/api/static ./static

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
