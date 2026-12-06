# Household Expenses: one image, one file. API, web pages, ML, and an optional built-in PostgreSQL.
#
#   docker build -t household .
#   docker run -d --name household -p 8000:8000 -v household-data:/data household
#   open http://localhost:8000
#
# Add  --env-file .env  to use your own settings. With DATABASE_URL set (e.g. Neon) that database is
# used; without it PostgreSQL 17 runs inside the container with its data in the /data volume.
# The container runs `household` (the same command as locally) as a non-root user.
FROM debian:trixie-slim
LABEL app=household

ENV DEBIAN_FRONTEND=noninteractive \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates libgomp1 tini postgresql-17 \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --create-home --uid 10001 app \
 && mkdir -p /data && chown app:app /data

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv

WORKDIR /app
# Dependencies first (cached layer), then the code.
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/
RUN uv python install 3.14.5 \
 && uv sync --frozen --no-dev --no-install-workspace
COPY backend/ backend/
COPY frontend/ frontend/
RUN uv sync --frozen --no-dev \
 && rm -rf backend/tests /root/.cache

ENV HOUSEHOLD_DATA_DIR=/data \
    HOST=0.0.0.0 \
    PORT=8000 \
    STORAGE_BACKEND=local
USER app
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status==200 else 1)"]
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["household"]
