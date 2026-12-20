# RowFlow in one container: FastAPI serves the API and the built React app.
# Public-demo limits are ON by default here; run with -e ROWFLOW_PUBLIC_DEMO=0
# for local-size limits. No secrets are baked in (see .dockerignore).

# --- 1. Build the frontend ----------------------------------------------------
FROM node:24-slim AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# --- 2. Python runtime ----------------------------------------------------------
FROM python:3.12-slim AS app
COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    ROWFLOW_PUBLIC_DEMO=1 \
    ROWFLOW_STATIC_DIR=/app/web/dist \
    PORT=8000

WORKDIR /app/api
COPY api/pyproject.toml api/uv.lock ./
# The project is a packaged uv project (console entry point), so the package
# source must be present before `uv sync` installs it.
COPY api/rowflow ./rowflow
RUN uv sync --locked --no-dev
COPY --from=web /src/web/dist /app/web/dist

RUN useradd --create-home --uid 10001 rowflow
USER rowflow

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD ["/app/api/.venv/bin/python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT', '8000'), timeout=2)"]

# One worker: runs live in this process's memory.
# Caddy runs on the host and proxies to this container over loopback
# (run with --network host), so X-Forwarded-For is trusted only from
# 127.0.0.1 and gives true per-IP public-demo rate limiting.
CMD ["sh", "-c", "exec /app/api/.venv/bin/uvicorn rowflow.main:app --host 0.0.0.0 --port ${PORT} --workers 1 --proxy-headers --forwarded-allow-ips=127.0.0.1"]
