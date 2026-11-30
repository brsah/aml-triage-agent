# syntax=docker/dockerfile:1.7
# Argus backend image: one image, two roles (API: default CMD; worker: `argus worker`).
# Multi-stage: dependencies are resolved from uv.lock in a builder; the runtime stage has no
# compilers, runs as a non-root user with a read-only-friendly layout.

ARG PYTHON_IMAGE=python:3.12-slim-bookworm
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.10

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /usr/local/bin/uv
# Generous download timeout: large wheels (torch, scipy) time out on slow links at the 30 s default.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_HTTP_TIMEOUT=300
WORKDIR /app
# Dependencies first (cached unless the lock changes).
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project --python /usr/local/bin/python3
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --python /usr/local/bin/python3

FROM ${PYTHON_IMAGE} AS runtime
ARG PRELOAD_EMBEDDINGS=false
LABEL org.opencontainers.image.title="argus-backend" \
      org.opencontainers.image.description="Argus AI API and investigation worker" \
      org.opencontainers.image.licenses="MIT"
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/app/.cache/huggingface \
    ARGUS_DATA_DIR=/app/data \
    ARGUS_RUNS_DIR=/tmp/argus-runs \
    ARGUS_MODEL_DIR=/app/models
# Apply Debian security fixes released after the base tag was built.
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*
RUN groupadd --system --gid 10001 argus \
 && useradd --system --uid 10001 --gid argus --home-dir /app --shell /usr/sbin/nologin argus
WORKDIR /app
COPY --from=builder --chown=argus:argus /app/.venv /app/.venv
COPY --from=builder --chown=argus:argus /app/src /app/src
COPY --chown=argus:argus alembic.ini ./
COPY --chown=argus:argus migrations ./migrations
COPY --chown=argus:argus models ./models
COPY --chown=argus:argus data/policies ./data/policies
COPY --chown=argus:argus data/regulations/SOURCES.md ./data/regulations/SOURCES.md
# Optionally bake the BGE model into the image, so containers with a read-only filesystem and
# HF_HUB_OFFLINE=1 never download it (CI builds release images with PRELOAD_EMBEDDINGS=true).
RUN if [ "$PRELOAD_EMBEDDINGS" = "true" ]; then \
      python -c "from sentence_transformers import SentenceTransformer as S; S('BAAI/bge-large-en-v1.5')" \
      && chown -R argus:argus "$HF_HOME"; \
    fi
USER argus
EXPOSE 8000 9100
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).status == 200 else 1)"
CMD ["uvicorn", "argus.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header", "--workers", "2"]
