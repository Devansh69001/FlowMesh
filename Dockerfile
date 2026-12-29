# FlowMesh backend image.
#
# Multi-stage so the runtime layer carries no build toolchain, and the app
# runs as an unprivileged user -- a workflow engine that makes outbound calls
# should not also be running as root.

FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install -r requirements.txt


FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH"

# curl is used by the compose healthcheck.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 flowmesh

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY backend ./backend
COPY evaluation ./evaluation
COPY scripts ./scripts
COPY workflows ./workflows
COPY migrations ./migrations
COPY alembic.ini pyproject.toml ./

# /app itself stays root-owned and read-only to the app user. Anything the
# container legitimately writes (a SQLite file, when no Postgres is wired up)
# goes here, which is the only directory the unprivileged user owns.
RUN mkdir -p /app/data && chown flowmesh:flowmesh /app/data

# Overridden by compose, which points the API at Postgres. The default keeps
# a bare `docker run` working without writing outside /app/data.
ENV DATABASE_URL=sqlite+aiosqlite:////app/data/flowmesh.db

USER flowmesh

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://localhost:8000/api/v1/health || exit 1

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
