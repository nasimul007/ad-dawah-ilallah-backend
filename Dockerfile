# syntax=docker/dockerfile:1

# =============================================================================
# Stage 1: builder - compiles wheels for anything with C extensions
# (psycopg2-binary ships its own wheel, but cryptography/pillow etc. may not
# have a matching manylinux wheel for every platform, so we keep a real
# build toolchain here and never ship it in the runtime image).
# =============================================================================
FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    python3-dev \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt

# Build wheels into /wheels instead of installing directly, so the runtime
# stage can install from pre-built wheels without needing a compiler at all.
RUN pip install --upgrade pip && \
    pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt

# =============================================================================
# Stage 2: runtime - slim image, no compiler, non-root user
# =============================================================================
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    GUNICORN_WORKERS=3 \
    GUNICORN_TIMEOUT=120

WORKDIR /app

# postgresql-client provides `pg_isready`/psql for operational debugging;
# libpq5 is the runtime (non-dev) client library psycopg2 needs.
RUN apt-get update && apt-get install -y --no-install-recommends \
    postgresql-client \
    libpq5 \
    curl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system app && useradd --system --gid app --create-home --home-dir /home/app app

COPY --from=builder /wheels /wheels
COPY requirements.txt /app/requirements.txt
RUN pip install --upgrade pip && \
    pip install --no-cache-dir --no-index --find-links=/wheels -r requirements.txt && \
    rm -rf /wheels

COPY --chown=app:app . /app/

COPY --chown=app:app docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh && \
    chmod +x /usr/local/bin/docker-entrypoint.sh

# media/static are created here for local/dev convenience; in the compose
# stack they are replaced by named volumes mounted at the same paths.
RUN mkdir -p /app/media /app/staticfiles && chown -R app:app /app/media /app/staticfiles

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -f http://localhost:8000/admin/login/ || exit 1

ENTRYPOINT ["docker-entrypoint.sh"]

# gunicorn flags:
#   --workers      : from GUNICORN_WORKERS env var (set per-environment)
#   --timeout      : GUNICORN_TIMEOUT, generous default since this app
#                     handles large video/file uploads synchronously
#   --access/error-logfile -  : log to stdout/stderr for container log
#                                collection instead of files inside the image
CMD exec gunicorn config.wsgi:application \
    --bind 0.0.0.0:8000 \
    --workers ${GUNICORN_WORKERS} \
    --timeout ${GUNICORN_TIMEOUT} \
    --access-logfile - \
    --error-logfile -
