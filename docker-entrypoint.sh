#!/bin/sh
# Entrypoint for the web (gunicorn) container.
# Runs at container START, once the real environment (.env / compose env_file)
# is available - this is why collectstatic and migrate happen here rather
# than at image build time (settings.py requires SECRET_KEY and DB_* from
# the environment with no default, so they cannot run during `docker build`).
set -e

DB_HOST="${DB_HOST:-db}"
DB_PORT="${DB_PORT:-5432}"

echo "entrypoint: waiting for postgres at ${DB_HOST}:${DB_PORT}..."
attempt=0
max_attempts=60
until python -c "
import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(2)
try:
    s.connect(('${DB_HOST}', ${DB_PORT}))
except OSError:
    sys.exit(1)
finally:
    s.close()
"; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge "$max_attempts" ]; then
        echo "entrypoint: postgres did not become reachable after ${max_attempts} attempts, giving up." >&2
        exit 1
    fi
    echo "entrypoint: postgres not reachable yet (attempt ${attempt}/${max_attempts}), retrying in 2s..."
    sleep 2
done
echo "entrypoint: postgres is reachable."

echo "entrypoint: running migrations..."
python manage.py migrate --noinput

echo "entrypoint: seeding RBAC permissions/roles (idempotent)..."
python manage.py seed_rbac

echo "entrypoint: collecting static files..."
python manage.py collectstatic --noinput

echo "entrypoint: starting: $*"
exec "$@"
