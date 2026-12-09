# syntax=docker/dockerfile:1
# =============================================================================
# Build stage: a virtualenv holding exactly the dependency set locked in uv.lock
# =============================================================================
FROM python:3.14-slim AS builder

# Pinned uv release; it reads uv.lock and verifies the recorded hashes.
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3 \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /build

# Locked dependencies first (cached until pyproject.toml or uv.lock change).
# --locked fails the build if uv.lock is out of date with pyproject.toml; nothing
# is re-resolved. --no-dev leaves out ruff and pytest.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --extra mcp --no-install-project

# The package itself, installed non-editable so /build is not needed at runtime.
# README.md is the package readme (pyproject.toml); the build backend needs it.
COPY README.md LICENSE ./
COPY src/ ./src/
RUN uv sync --locked --no-dev --extra mcp --no-editable

# =============================================================================
# Runtime stage: itamx MCP over streamable HTTP, path-secret auth, tini as PID 1
# =============================================================================
FROM python:3.14-slim

LABEL org.opencontainers.image.title="itamx-mcp" \
      org.opencontainers.image.description="ITA Matrix MCP server (streamable HTTP, path-secret auth)"

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    tini \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

# Same base image as the builder, so the venv's interpreter link resolves. Owned by
# root and read-only to the service user. No uv, pip build or network at this stage.
COPY --from=builder /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

# Non-root user. /data (itamx response and key cache) is the only writable path
# besides /tmp; creating it here gives a fresh named volume the right owner.
RUN groupadd -g 1000 mcp && \
    useradd -u 1000 -g 1000 -M -d /data/home -s /usr/sbin/nologin mcp && \
    mkdir -p /data/home /data/cache && \
    chown -R mcp:mcp /data
USER mcp

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV HOME=/data/home
ENV ITAMX_CACHE_DIR=/data/cache
# Binding all interfaces makes MCP_API_KEY mandatory: without it the server refuses
# to start (it serves unauthenticated only on a loopback address).
ENV HOST=0.0.0.0
ENV PORT=8000

EXPOSE 8000

# Public endpoint; carries no secret and does not touch Matrix.
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/app/health', timeout=2).read()" || exit 1

ENTRYPOINT ["tini", "--"]
# server_remote.run(): no access log, no server header, 10 s graceful shutdown.
CMD ["itamx-mcp-http"]
