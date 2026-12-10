# syntax=docker/dockerfile:1
# Two images from one Dockerfile:
#   --target api     → lightweight FastAPI server (no browsers)
#   --target worker  → crawler + daily scheduler, with Chromium + virtual display
# docker-compose.yml at the repo root builds both — see the comments there.

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements-core.txt .
RUN pip install -r requirements-core.txt

# ── API ──────────────────────────────────────────────────────────────────────
FROM base AS api
COPY . .
# Code is owned by root and read-only to the app user; only the data
# folders are writable (container root filesystem is read_only in compose).
RUN useradd --create-home --uid 10001 app \
 && mkdir -p /app/exports /app/cookies /app/browser_profiles \
 && chown app:app /app/exports /app/cookies /app/browser_profiles
USER app
ENV APP_ROLE=api API_HOST=0.0.0.0 API_PORT=8000
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"
CMD ["python", "main.py", "serve"]

# ── Worker ───────────────────────────────────────────────────────────────────
FROM base AS worker
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      chromium xvfb xauth \
      fonts-liberation fonts-noto-core fonts-noto-color-emoji \
      ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY requirements-browser.txt .
RUN pip install -r requirements-browser.txt
COPY . .
# Chrome opens untrusted websites → never run it as root.
# sed: tolerate Windows (CRLF) line endings in the script
RUN sed -i 's/\r$//' docker/worker-entrypoint.sh \
 && chmod 755 docker/worker-entrypoint.sh \
 && useradd --create-home --uid 10001 app \
 && mkdir -p /app/exports /app/cookies /app/browser_profiles \
 && chown app:app /app/exports /app/cookies /app/browser_profiles
USER app
ENV APP_ROLE=worker \
    BROWSER_EXECUTABLE_PATH=/usr/bin/chromium \
    BROWSER_NO_SANDBOX=true \
    BROWSER_FALLBACKS=nodriver
CMD ["docker/worker-entrypoint.sh"]
