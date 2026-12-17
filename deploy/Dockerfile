# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Hangar — multi-stage image (Constitution V: a single, self-contained stack).
#
# Stage 1 (node, build platform):    build the Vite + React SPA  ->  /frontend/dist
# Stage 2 (python, build platform):  export the locked backend requirements (with hashes)
#                                    from backend/uv.lock and build the backend wheel
# Stage 3 (python, target platform): install exactly those requirements, then the wheel,
#                                    copy the SPA into a static dir, and serve everything
#                                    from one Uvicorn process.
#
# Locked inputs (spec 005, FR-009): every base and tool image is pinned by digest (Dependabot's
# docker ecosystem updates the digests); the SPA installs from frontend/package-lock.json with
# `npm ci`; the backend installs from backend/uv.lock with `pip --require-hashes`. A lockfile
# that has drifted from its manifest FAILS the build (`uv export --locked`) instead of being
# silently re-resolved. A build that produces no SPA entry page also fails: the image never
# ships an empty UI.
#
# Stages 1 and 2 produce architecture-independent output, so they run on the build host's
# platform ($BUILDPLATFORM) even in a multi-platform build; only stage 3 runs per target.
#
# The backend exposes the API under /api/v1/* and a root /health for the container
# healthcheck, and serves the built SPA from /app/static (HANGAR_STATIC_DIR) with an
# index.html fallback for client-side routes (create_app() -> _mount_spa()).
#
# Build context is the REPOSITORY ROOT (see docker-compose.yml `build.context`).
# ---------------------------------------------------------------------------

# ---- Stage 1: build the SPA ------------------------------------------------
# node:26-slim
FROM --platform=$BUILDPLATFORM node:26-slim@sha256:d1bc497dd8ceb2b022365a924f667bca16d1cfe64079911ede70f426a8346818 AS frontend
WORKDIR /frontend

# Both files are named explicitly: a missing lockfile fails the COPY, never falls back to an
# unlocked `npm install`.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build \
    && test -s dist/index.html

# ---- Stage 2: locked backend requirements + wheel -------------------------
# python:3.14-slim
FROM --platform=$BUILDPLATFORM python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS backend-deps

# uv 0.11.32
COPY --from=ghcr.io/astral-sh/uv:0.11.32@sha256:df4cae8f3a96d175e2e5f992e597550000edbe78fdc2594d5cd8de1a217f504c /uv /bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1

WORKDIR /build/backend
COPY backend/pyproject.toml backend/uv.lock ./
# --locked: fail if uv.lock is out of date with pyproject.toml. Runtime dependencies only,
# plus the `postgres` extra so the same image can target Postgres without a rebuild.
RUN uv export --locked --no-dev --no-emit-project --extra postgres \
        --format requirements-txt --output-file /build/requirements.txt

COPY backend/src ./src
RUN uv build --wheel --out-dir /build/dist \
    && ls -1 /build/dist/*.whl

# ---- Stage 3: backend runtime ---------------------------------------------
# python:3.14-slim
FROM python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS runtime

# Predictable, unbuffered Python; no .pyc clutter; pip without a cache layer.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Debian security fixes published after the pinned base image was built, then curl for the
# healthcheck (hits /health). The base stays pinned by digest; the upgrade keeps the release's
# vulnerability scan (fixable HIGH/CRITICAL findings block a release) from failing on OS
# packages that Debian has already patched. Trade-off: two builds of one commit on different
# days can carry different OS package versions; the release record names the digest it built.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# Exactly the locked, hash-verified requirements; then the wheel with no dependency
# resolution at all. The Alembic migrations live inside the package
# (backend/src/hangar/migrations), so they install with it and the app applies them on
# startup (hangar.persistence.db.apply_migrations).
COPY --from=backend-deps /build/requirements.txt /tmp/requirements.txt
COPY --from=backend-deps /build/dist /tmp/dist
RUN pip install --require-hashes --no-deps -r /tmp/requirements.txt \
    && pip install --no-deps /tmp/dist/*.whl \
    && pip check \
    && rm -rf /tmp/requirements.txt /tmp/dist

# The built SPA (stage 1 guarantees dist/index.html exists).
COPY --from=frontend /frontend/dist ./static

# Run as a non-root user (defense in depth). The named volume mounted at
# /data (see compose) holds the SQLite db + state and is chowned to this user.
RUN useradd --create-home --uid 10001 hangar \
    && mkdir -p /data \
    && chown -R hangar:hangar /app /data
USER hangar

# Default DB location lives on the mounted volume (SQLite). To use Postgres, set
# the discrete HANGAR_POSTGRES_* vars in the env_file — HANGAR_POSTGRES_HOST takes
# precedence over this default. A full HANGAR_DATABASE_URL also overrides it.
ENV HANGAR_DATABASE_URL="sqlite+aiosqlite:////data/hangar.db" \
    HANGAR_STATIC_DIR="/app/static"

# The container binds 0.0.0.0 INSIDE its own network namespace. `python -m hangar`
# binds exactly HANGAR_HOST:HANGAR_PORT, so the startup gate checks the address the
# socket really uses (spec 003). In a bridge network every interface 0.0.0.0 covers is
# private, so forward-auth and oidc start as is; disabled mode (loopback-only) needs
# HANGAR_ALLOW_PUBLIC_BIND=true, which the Compose files set (their publish is loopback-only).
ENV HANGAR_HOST="0.0.0.0" \
    HANGAR_PORT="8000"
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["python", "-m", "hangar"]
