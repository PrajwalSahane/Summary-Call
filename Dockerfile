# Multi-arch image. python:3.13-slim and node:24 publish linux/arm64 and linux/amd64.
# OCR models are downloaded in this build, never when a request is served.

FROM node:24-bookworm-slim AS frontend
WORKDIR /src
COPY Frontend/package.json Frontend/package-lock.json ./
RUN npm ci
COPY Frontend/ ./
# Baked into the SPA at build time. Compose passes both values from .env.
# VITE_BASE_PATH must match the runtime APP_BASE_PATH (empty, or /v1).
ARG VITE_GOOGLE_CLIENT_ID=
ARG VITE_BASE_PATH=
ENV VITE_GOOGLE_CLIENT_ID=$VITE_GOOGLE_CLIENT_ID \
    VITE_BASE_PATH=$VITE_BASE_PATH
RUN npm run build

FROM python:3.13-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.12.5 /uv /usr/local/bin/uv
WORKDIR /app
# RapidOCR imports OpenCV, which loads these X11/GL libraries even for a headless import.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 libxcb1 libgl1 libglib2.0-0 libsm6 libxext6 libxrender1 \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml uv.lock ./
COPY tally-bridge-app/pyproject.toml tally-bridge-app/pyproject.toml
COPY Dashboard/pyproject.toml Dashboard/pyproject.toml
COPY main.py settings.py security.py security_headers.py billing_service.py db.py date_norm.py ./
COPY accounting ./accounting
COPY AI ./AI
COPY Database ./Database
COPY structured_outputs ./structured_outputs
COPY config.toml ./
COPY scripts/prepare_local_ocr.py scripts/prepare_local_ocr.py
RUN uv sync --locked --no-dev \
    && uv run --no-sync python scripts/prepare_local_ocr.py
COPY --from=frontend /src/dist ./Frontend/dist
ENV APP_ENV=production \
    DOCS_DIR=/var/data/statements \
    PYTHON_DOTENV_DISABLED=1
VOLUME ["/var/data/statements"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=5 \
    CMD ["python", "-c", "import os,urllib.request; base=os.environ.get('APP_BASE_PATH','').strip().rstrip('/'); base=base if not base or base.startswith('/') else '/'+base; urllib.request.urlopen('http://127.0.0.1:8000'+base+'/api/ready')"]
CMD ["uv", "run", "--no-sync", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
