# Docker Setup for Ad Dawah Ilallah Backend

This guide explains how to run the Django application, PostgreSQL, Redis, and
Celery (worker + beat) using Docker Compose.

## Prerequisites

- Docker and the Docker Compose plugin (`docker compose ...`, not the old
  standalone `docker-compose`) installed on your system.

## Files

1. **Dockerfile** - multi-stage build (a `builder` stage compiles wheels, the
   `runtime` stage is a slim image with no compiler, running as a non-root
   `app` user). Ends by execing `gunicorn` behind `docker-entrypoint.sh`.
2. **docker-entrypoint.sh** - runs at container *start* (not build time):
   waits for Postgres to accept connections, runs `migrate --noinput`, runs
   `collectstatic --noinput`, then `exec`s the container's `CMD` (gunicorn,
   or the celery command) so `SIGTERM` reaches the actual process for clean
   shutdowns/restarts.
3. **docker-compose.yml** - the production-shaped stack: `db` (Postgres),
   `redis`, `web` (gunicorn), `celery_worker`, `celery_beat`. No source
   bind-mount - the image is what actually runs.
4. **docker-compose.override.yml** - local dev convenience only. Compose
   merges it automatically. It bind-mounts the repo over `/app` so code
   edits show up without rebuilding. To run the stack *without* it (i.e.
   the same shape as production):
   ```bash
   docker compose -f docker-compose.yml up --build
   ```
5. **.dockerignore** - keeps `venv/`, `.git/`, `staticfiles/`, `*.bak`, and
   any `.env*` file (other than the tracked `.env.example`) out of the
   build context/image.

## Environment variables

`config/settings.py` reads everything from the environment - there are no
hardcoded secrets. **`.env.example` is the authoritative list.** Copy it and
fill in real values before running anything:

```bash
cp .env.example .env
```

Two things settings.py enforces that are easy to miss:

- **`SECRET_KEY` is required with no default.** The process refuses to boot
  without it. Generate one with:
  ```bash
  python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
  ```
- **`DB_SSLMODE` defaults to `require`.** That's correct for a managed
  Postgres (Neon/RDS/Azure) but a plain Postgres container in this compose
  stack has no TLS listener and will refuse `require`. `docker-compose.yml`
  already overrides this to `DB_SSLMODE=prefer` for the `web`/`celery_*`
  services so the bundled `db` container works out of the box; if you point
  this stack at a managed database instead, remove that override (or set it
  back to `require` in your `.env`).

`env_file: .env` is set on every service, so all variables in `.env.example`
(R2/S3 credentials, Turnstile, email, YouTube API, throttle rates, etc.)
reach the containers - not just the `DB_*` ones.

## Quick start

```bash
cp .env.example .env   # fill in SECRET_KEY, DB_PASSWORD, etc.
docker compose up --build
```

This builds the image, starts `db` and `redis` (with healthchecks), then
starts `web` once they're healthy. `web`'s entrypoint waits for Postgres,
runs migrations (including `rest_framework_simplejwt.token_blacklist`, which
is a **new app as of this settings.py revision - required on first deploy**
even on an existing database), runs `collectstatic`, and execs gunicorn.
`celery_worker` and `celery_beat` wait on `web`'s healthcheck before
starting, so they don't touch the DB before migrations have run.

Access:
- **API**: http://localhost:8000
- **Admin panel**: http://localhost:8000/admin/

Stop:
```bash
docker compose down
# or, to also drop the named volumes (db data, static, media):
docker compose down -v
```

## Common commands

```bash
# Logs
docker compose logs -f web
docker compose logs -f celery_worker

# Django management commands
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py migrate
docker compose exec web python manage.py shell

# Postgres shell
docker compose exec db psql -U ad_dawah -d ad_dawah
```

## Why collectstatic runs at container start, not build time

The old Dockerfile ran `collectstatic` during `docker build` with `|| true`,
silently swallowing failures. That approach is no longer possible anyway:
`config/settings.py` now calls `config('SECRET_KEY')` with no default, so any
management command - including `collectstatic` - raises immediately if
`SECRET_KEY` isn't set, and it deliberately isn't available at build time.
Rather than inject a throwaway build-time `SECRET_KEY` just to keep
`collectstatic` at build time, `docker-entrypoint.sh` runs it at container
start (after `.env`/`env_file` values are actually present) and lets it fail
loudly (no `|| true`) - a broken static pipeline should stop the container
from serving traffic, not disappear into build logs.

## Volumes

- `postgres_data` - Postgres data directory
- `static_volume` - collected static files (mounted at `/app/staticfiles`,
  matching `STATIC_ROOT`), served by WhiteNoise
- `media_volume` - user-uploaded media (mounted at `/app/media`)

## Troubleshooting

**Web can't reach the database** - check `docker compose ps` for `db`
health, and `docker compose logs db`. Also check `DB_SSLMODE`: if you've
pointed this stack at a real managed database, `require` is correct; against
the bundled `db` container it must be `prefer` or `disable`.

**Container exits immediately on first boot** - almost always a missing
`SECRET_KEY`, `DB_PASSWORD`, or other required value in `.env`. Check
`docker compose logs web`.

**Port already in use** - change the host side of the port mapping in
`docker-compose.yml`, e.g. `"8001:8000"`.
