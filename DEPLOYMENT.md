# Backend deployment — VPS with Docker

How to run the Django API (gunicorn + PostgreSQL + Redis + Celery worker + Celery beat) on a
single Ubuntu VPS with Docker Compose, behind nginx with HTTPS.

```
Internet ──443──▶ nginx (TLS, on the host) ──▶ 127.0.0.1:8000 ──▶ web (gunicorn, Django)
                                                                   │
                         celery_worker ◀── redis ◀─────────────────┤ (emails, video jobs)
                         celery_beat  (hourly due-date reminders, scheduled announcements)
                                                                   │
                                                        db (PostgreSQL 16, named volume)
```

Everything except nginx runs from `docker-compose.yml`. The examples use `example.com` for the
frontend and `api.example.com` for this API — replace them with your domains.

---

## 1. Prerequisites

- Ubuntu 22.04/24.04 VPS, **2 vCPU / 4 GB RAM** minimum (Postgres + 3 gunicorn workers + Celery).
- DNS: an `A` record for `api.example.com` → the VPS IP (and the frontend domain, see the
  frontend `DEPLOYMENT.md`). **Both must share a parent domain** (`example.com`) — login cookies
  are shared between them (see §3, *Cookies*).
- Ports 22, 80, 443 open. Port 8000 must **not** be public.
- Object storage (Cloudflare R2 or any S3-compatible bucket) for uploads, an SMTP account for
  email, Cloudflare Turnstile keys for the public sign-up/login forms.

## 2. Server setup (once)

```bash
# Docker Engine + Compose plugin
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER && newgrp docker

# nginx + certbot + firewall
sudo apt-get update && sudo apt-get install -y nginx certbot python3-certbot-nginx git
sudo ufw allow OpenSSH && sudo ufw allow 'Nginx Full' && sudo ufw enable

# Code
sudo mkdir -p /srv/dawah && sudo chown $USER /srv/dawah && cd /srv/dawah
git clone https://github.com/nasimul007/ad-dawah-ilallah-backend.git backend
cd backend
git checkout <branch-or-tag-to-deploy>
```

> **Remove the dev override on the server.** `docker-compose.override.yml` is merged
> automatically by `docker compose` and bind-mounts the source with `DEBUG=True`. On the VPS
> delete it (`rm docker-compose.override.yml`) or always run `docker compose -f docker-compose.yml …`.
> The commands below assume it has been deleted.

## 3. Configure `.env`

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

`.env.example` documents every variable. The ones you must set for production:

| Variable | Production value | Notes |
|---|---|---|
| `SECRET_KEY` | long random string | `python3 -c "import secrets; print(secrets.token_urlsafe(64))"`. Never reuse the one from git history. |
| `DEBUG` | `False` | |
| `ALLOWED_HOSTS` | `api.example.com` | hostnames only |
| `TRUSTED_PROXY_COUNT` | `1` (nginx) / `2` (Cloudflare proxy + nginx) | used for client IPs in throttling and audit logs |
| `CORS_ALLOWED_ORIGINS` | `https://example.com,https://www.example.com` | the frontend origins |
| `CSRF_TRUSTED_ORIGINS` | same as CORS (or leave blank) | |
| `FRONTEND_URL` | `https://example.com` | links in emails (password reset, notifications) |
| `DEFAULT_SIGNUP_INSTITUTION_CODE` | your institution's `code` | public sign-ups are placed here |
| `DB_NAME` / `DB_USER` / `DB_PASSWORD` | your choice, strong password | `DB_HOST`/`DB_PORT` are set by compose |
| `DB_SSLMODE` | leave unset | compose sets `prefer` for the local Postgres container |
| `AUTH_COOKIE_DOMAIN` | `.example.com` | **required** when frontend and API are on different subdomains |
| `AUTH_COOKIE_SECURE` | `True` | |
| `AUTH_COOKIE_SAMESITE` | `Lax` | correct for `example.com` + `api.example.com` |
| `SECURE_SSL_REDIRECT` | `True` | nginx must send `X-Forwarded-Proto` (config below) |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_S3_BUCKET_NAME`, `AWS_S3_ENDPOINT_URL`, `AWS_S3_PUBLIC_URL` | R2/S3 credentials | uploads (images, assignment/exam files) |
| `CLOUDFLARE_TURNSTILE_SECRET_KEY` | Turnstile secret | **must be set** — with `DEBUG=False` and no secret, login/sign-up fail closed |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL` | SMTP | password reset + notification emails (sent by Celery) |
| `EXPOSE_API_DOCS` | `False` | Swagger/Redoc off in production |

Leave `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` as they are — compose points them at the
`redis` container.

**Cookies.** Login sets an HttpOnly `access_token`/`refresh_token` pair plus a non-secret
`dawah_auth` flag cookie that the Next.js middleware reads to decide whether to show the login
page. With the frontend on `example.com` and the API on `api.example.com`, `AUTH_COOKIE_DOMAIN`
**must** be `.example.com`, or the frontend never sees the flag and every protected page bounces to
login.

## 4. First start

```bash
docker compose build
docker compose up -d
docker compose ps          # all services "running", web + db + redis "healthy"
docker compose logs -f web # wait for "starting: gunicorn ..."
```

On every start the `web` container's entrypoint waits for Postgres, then runs
`migrate`, `seed_rbac` (permission codes + built-in roles, idempotent) and `collectstatic`.
Static files are served by WhiteNoise from gunicorn, so nginx only needs to proxy.

Create the first administrator and institution:

```bash
docker compose exec web python manage.py createsuperuser
```

Then sign in to the frontend as that user and create the institution (Organization →
Institutions); set its code as `DEFAULT_SIGNUP_INSTITUTION_CODE` in `.env` and run
`docker compose up -d` to apply. Create staff accounts under **Users** and give them the
**Institution Admin** or **Instructor** role; students can sign up or be created by an admin.

> A Django *superuser* is treated as a platform super admin and sees everything. Don't give
> superuser status to accounts that should only be students or staff.

## 5. nginx + HTTPS

`/etc/nginx/sites-available/api.example.com`:

```nginx
server {
    listen 80;
    server_name api.example.com;

    # Large uploads (videos, assignment files) - keep in step with GUNICORN_TIMEOUT.
    client_max_body_size 200M;
    proxy_read_timeout 120s;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/api.example.com /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d api.example.com     # adds the 443 server block + auto-renewal
```

Check: `curl -I https://api.example.com/admin/login/` → `200`.

The `web` service publishes on `127.0.0.1:8000` only (`WEB_BIND`/`WEB_PORT` in `.env` change
this). If you put Cloudflare's proxy in front, set `TRUSTED_PROXY_COUNT=2`.

## 6. Updating

```bash
cd /srv/dawah/backend
git pull
docker compose build
docker compose up -d          # entrypoint applies migrations + seed_rbac automatically
docker image prune -f
```

Take a database backup (§7) before deploying releases that contain migrations. The brief
restart of `web` drops in-flight requests; the blue-green GitHub Actions workflow in
`.github/workflows/deploy-dev.yml` is the zero-downtime alternative.

## 7. Backups

The database lives in the `postgres_data` volume. Nightly dump via cron (`crontab -e`):

```cron
15 2 * * * cd /srv/dawah/backend && docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > /srv/dawah/backups/db-$(date +\%F).dump && find /srv/dawah/backups -name 'db-*.dump' -mtime +14 -delete
```

Copy the backup directory off the server too (e.g. `rclone` to R2). Restore:

```bash
docker compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < db-YYYY-MM-DD.dump
```

Uploaded files (images, assignment and exam files, videos before they go to YouTube) live in
object storage, not on the VPS. Still include the `media_volume` volume in server snapshots
in case legacy files were saved locally.

## 8. Operations

| Task | Command |
|---|---|
| Logs | `docker compose logs -f web` / `celery_worker` / `celery_beat` |
| Django shell | `docker compose exec web python manage.py shell` |
| Re-seed roles after adding permission codes | `docker compose exec web python manage.py seed_rbac` (also runs on every start) |
| Send due-date reminders now | `docker compose exec web python manage.py send_due_reminders` |
| Auto-submit expired exam attempts | `docker compose exec web python manage.py close_expired_attempts` |
| Restart one service | `docker compose restart celery_worker` |

Background jobs: `celery_worker` sends notification/password-reset emails and handles video
uploads; `celery_beat` runs the hourly due-date reminders, scheduled announcements and daily
cleanup, failed-video retries and expired-token flushing. If Redis is down the API keeps working (emails are queued in the background and just
won't send).

## 9. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Every page in the frontend redirects to login after signing in | `AUTH_COOKIE_DOMAIN` not set to the shared parent domain, or the frontend isn't on HTTPS. |
| Login/sign-up says "Security verification failed" | `CLOUDFLARE_TURNSTILE_SECRET_KEY` missing/wrong, or the Turnstile site key's hostname list doesn't include the frontend domain. |
| Browser console shows CORS errors | Frontend origin missing from `CORS_ALLOWED_ORIGINS` (exact scheme + host). |
| Redirect loop on `https://api…` | nginx isn't sending `X-Forwarded-Proto`, so Django keeps redirecting to HTTPS. |
| `400 Bad Request` from Django | Host not in `ALLOWED_HOSTS`. |
| Students see staff features | That account is a Django superuser or holds a staff role — check Users → roles. |
| `web` unhealthy, `db` errors in logs | `DB_PASSWORD` changed after the volume was created; Postgres keeps the original password. |

## 10. Security checklist before going live

- [ ] Fresh `SECRET_KEY`, DB password and Turnstile secret (old values exist in git history — rotate them).
- [ ] `DEBUG=False`, `EXPOSE_API_DOCS=False`, `docker-compose.override.yml` removed.
- [ ] Port 8000 not reachable from outside (`curl http://<vps-ip>:8000` from your laptop fails).
- [ ] `.env` is `chmod 600` and not in git.
- [ ] Object-storage prefixes for assignment/exam files are private (files are served via signed URLs).
- [ ] Backups run and a restore has been tested once.
- [ ] Test accounts (`e2e_*`) from development are not present in the production database.
