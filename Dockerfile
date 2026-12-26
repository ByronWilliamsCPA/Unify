# Multi-stage Dockerfile for Foundry Unify
# Optimized for production with security best practices and minimal image size.
#
# Both stages use Chainguard's Wolfi-based Python images, which are rebuilt
# continuously and ship with a near-zero CVE surface (no perl, curl, ncurses,
# or other base-OS packages that carry the CVEs debian-slim and distroless do).
# The -dev variant provides a shell and apk for building; the minimal runtime
# has neither. Both pin the same Python version, so the resolved virtual
# environment's interpreter symlink stays valid when copied across stages.

# =============================================================================
# Stage 1: Builder - Install dependencies
# =============================================================================
# Chainguard python:latest-dev (Wolfi). The digest makes the build reproducible;
# the tag tells Renovate which image to take the next digest from. Without it
# Renovate reads "latest", the runtime image, which has no shell to build with.
FROM cgr.dev/chainguard/python:latest-dev@sha256:4c61dd87ad071360d0e20300b582792acdf241620ca7ff2e94d9906ef783fb98 AS builder

WORKDIR /app

# Use the image's own Python; never let uv download a standalone interpreter,
# otherwise the venv would reference a path that does not exist in the runtime.
# Bytecode is compiled here because the running container cannot write it.
ENV UV_PYTHON=/usr/bin/python \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

# Install UV (static binary) for fast dependency management
COPY --from=ghcr.io/astral-sh/uv:0.11.19@sha256:b46b03ddfcfbf8f547af7e9eaefdf8a39c8cebcba7c98858d3162bd28cf536f6 /uv /usr/local/bin/uv

# Install dependencies first (cached layer), then the project itself
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
# The project goes into the virtual environment as a normal package, so the runtime
# stage needs no source tree and the package can only be imported from one place.
COPY README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

# Becomes the mount point of the local storage backend. A new named volume takes over
# the owner of the directory it is mounted on.
RUN mkdir /app/storage

# =============================================================================
# Stage 2: Runtime - Minimal Wolfi production image
# =============================================================================
# Chainguard python:latest (Wolfi minimal runtime). Digest-pinned, so "latest" does
# not float; Renovate updates the digest as the image is rebuilt.
# hadolint ignore=DL3007
FROM cgr.dev/chainguard/python:latest@sha256:7a4e243d92ce8af16120ca813b7ce38df49cc2c1c1e90d7a605b32a7c12f9146

# Metadata labels (OCI standard)
LABEL org.opencontainers.image.title="Foundry Unify"
LABEL org.opencontainers.image.description="OCR orchestration and layout analysis service for the Foundry RAG pipeline"
LABEL org.opencontainers.image.version="0.3.1"
LABEL org.opencontainers.image.authors="Byron Williams <byronawilliams@gmail.com>"
LABEL org.opencontainers.image.url="https://github.com/ByronWilliamsCPA/Unify"
LABEL org.opencontainers.image.source="https://github.com/ByronWilliamsCPA/Unify"
LABEL org.opencontainers.image.licenses="MIT"

WORKDIR /app

# Chainguard runtime already runs as the unprivileged "nonroot" user (uid 65532).
# The code stays owned by root, so the service cannot change it.
COPY --from=builder --chown=0:0 /app/.venv /app/.venv
COPY --from=builder --chown=65532:65532 /app/storage /data/storage

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    FOUNDRY_UNIFY_JSON_LOGS=true

EXPOSE 8000

# Liveness only: restarting this container cannot repair storage or docling-serve.
# Python-based health check (no curl/shell in the runtime image).
# Explicit timeout plus broad except: any probe error means unhealthy (exit 1)
# without a traceback, and a hung connection cannot outlive --timeout.
HEALTHCHECK --interval=30s --timeout=3s --start-period=40s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request\ntry:\n    sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health/live', timeout=2).status == 200 else 1)\nexcept Exception:\n    sys.exit(1)"]

# Chainguard python sets ENTRYPOINT ["python"]; clear it so CMD is the full
# invocation, then run uvicorn from the venv.
# The storage backend defaults to gcs, and with it the service does not start unless
# FOUNDRY_UNIFY_API_KEY is set (or FOUNDRY_UNIFY_ALLOW_UNAUTHENTICATED=true).
# One worker, and one replica: the list of running and failed jobs is kept in memory.
# On shutdown, requests get 30 seconds to finish, and one still running is answered
# with 503 SHUTTING_DOWN. A DoclingDOM is written atomically, so a job that is cut off
# leaves no partial output.
ENTRYPOINT []
CMD ["python", "-m", "uvicorn", "foundry_unify.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--timeout-graceful-shutdown", "30"]
