"""
Django settings for config project.

All environment-specific values are read from the environment (.env in dev).
Nothing secret is hardcoded here - see .env.example for the full list.
"""
from datetime import timedelta
from pathlib import Path

from decouple import Csv, config

BASE_DIR = Path(__file__).resolve().parent.parent

# -----------------------------
# Core security
# -----------------------------
# No default: the process refuses to start without an explicit key.
SECRET_KEY = config('SECRET_KEY')

DEBUG = config('DEBUG', cast=bool, default=False)

ALLOWED_HOSTS = config(
    'ALLOWED_HOSTS',
    cast=Csv(),
    default='localhost,127.0.0.1' if DEBUG else '',
)

# Comma-separated absolute origins, e.g. "https://dawahilallah.com,https://www.dawahilallah.com"
CORS_ALLOWED_ORIGINS = config(
    'CORS_ALLOWED_ORIGINS',
    cast=Csv(),
    default='http://localhost:3000,http://127.0.0.1:3000' if DEBUG else '',
)
CORS_ALLOW_CREDENTIALS = True

CSRF_TRUSTED_ORIGINS = config(
    'CSRF_TRUSTED_ORIGINS',
    cast=Csv(),
    default=','.join(CORS_ALLOWED_ORIGINS),
)

# Public sign-ups are placed in this institution (by Institution.code) so its
# admins can see and enroll them. Empty = sign-ups have no institution.
DEFAULT_SIGNUP_INSTITUTION_CODE = config('DEFAULT_SIGNUP_INSTITUTION_CODE', default='')

# Number of reverse proxies in front of Django that append to
# X-Forwarded-For (nginx -> 1, Cloudflare + nginx -> 2). 0 = ignore the header.
TRUSTED_PROXY_COUNT = config('TRUSTED_PROXY_COUNT', cast=int, default=0 if DEBUG else 1)

# Behind nginx/ALB terminating TLS, trust the forwarded proto header.
USE_X_FORWARDED_HOST = config('USE_X_FORWARDED_HOST', cast=bool, default=not DEBUG)
if config('SECURE_PROXY_SSL_HEADER', cast=bool, default=not DEBUG):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

SECURE_SSL_REDIRECT = config('SECURE_SSL_REDIRECT', cast=bool, default=not DEBUG)
SECURE_HSTS_SECONDS = config('SECURE_HSTS_SECONDS', cast=int, default=0 if DEBUG else 31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'

SESSION_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SAMESITE = 'Lax'

# -----------------------------
# Auth cookies (JWT is delivered via HttpOnly cookies, not headers)
# -----------------------------
# SameSite must be 'None' (with Secure) when the frontend is on a different
# registrable domain than the API; 'Lax' is correct for same-site deployments.
AUTH_COOKIE_ACCESS_NAME = 'access_token'
AUTH_COOKIE_REFRESH_NAME = 'refresh_token'
AUTH_COOKIE_SAMESITE = config('AUTH_COOKIE_SAMESITE', default='Lax')
AUTH_COOKIE_SECURE = config('AUTH_COOKIE_SECURE', cast=bool, default=not DEBUG)
# e.g. ".dawahilallah.com" so both app. and api. subdomains see the cookie.
AUTH_COOKIE_DOMAIN = config('AUTH_COOKIE_DOMAIN', default='') or None
AUTH_COOKIE_PATH = '/'
# Non-sensitive, readable-by-JS flag cookie the Next.js middleware gates on.
AUTH_FLAG_COOKIE_NAME = 'dawah_auth'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / "media"
AUTH_USER_MODEL = "accounts.User"

# -----------------------------
# Database
# -----------------------------
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': config('DB_NAME'),
        'USER': config('DB_USER'),
        'PASSWORD': config('DB_PASSWORD'),
        'HOST': config('DB_HOST', default='localhost'),
        'PORT': config('DB_PORT', default='5432'),
        'CONN_MAX_AGE': config('DB_CONN_MAX_AGE', cast=int, default=60),
        'OPTIONS': {
            # "require" for managed Postgres; "prefer"/"disable" for a local container.
            'sslmode': config('DB_SSLMODE', default='require'),
        },
    }
}

# -----------------------------
# Applications
# -----------------------------
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',

    # Third-party
    'rest_framework',
    'rest_framework_simplejwt.token_blacklist',
    'django_filters',
    'drf_spectacular',
    'corsheaders',

    # Project apps
    'accounts',
    'academics',
    'institutions',
    'forms',
    'files',
    'courses',
    'videos',
    'funds',
    'news',
    'activities',
    'branches',
    'public_courses',

    # EdTech platform (phases 3-6)
    'exams',
    'gradebook',
    'catalog',
    'learning',
    'engagement',
    'analytics',
]

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "accounts.authentication.CookieJWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_PAGINATION_CLASS": "utils.pagination.CustomPagination",
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": config('THROTTLE_ANON', default='60/min'),
        "user": config('THROTTLE_USER', default='1000/hour'),
        # Scoped throttles, applied per-view via `throttle_scope`.
        "login": config('THROTTLE_LOGIN', default='10/min'),
        "refresh": config('THROTTLE_REFRESH', default='30/min'),
        "password_reset": config('THROTTLE_PASSWORD_RESET', default='5/hour'),
        "registration": config('THROTTLE_REGISTRATION', default='10/hour'),
        "public_form": config('THROTTLE_PUBLIC_FORM', default='10/hour'),
    },
}

if not DEBUG:
    # No browsable API in production - it renders untrusted content and leaks the API surface.
    REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"] = [
        "rest_framework.renderers.JSONRenderer",
    ]

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=config('ACCESS_TOKEN_MINUTES', cast=int, default=60)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=config('REFRESH_TOKEN_DAYS', cast=int, default=7)),
    "AUTH_HEADER_TYPES": ("Bearer",),
    # Rotate on refresh and blacklist the consumed token so a stolen refresh
    # token cannot be replayed, and logout can actually revoke a session.
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Ad-Dawah Ilallah API",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    # Schema/docs endpoints are staff-only unless explicitly opened up.
    "SERVE_PERMISSIONS": (
        ["rest_framework.permissions.AllowAny"] if DEBUG
        else ["rest_framework.permissions.IsAdminUser"]
    ),
}

# Expose the API docs at all in production only when deliberately enabled.
EXPOSE_API_DOCS = config('EXPOSE_API_DOCS', cast=bool, default=DEBUG)

# -----------------------------
# Payments (SSLCOMMERZ)
# -----------------------------
SSLCOMMERZ_STORE_ID = config("SSLCOMMERZ_STORE_ID", default="")
SSLCOMMERZ_STORE_PASS = config("SSLCOMMERZ_STORE_PASS", default="")
SSLCOMMERZ_ISSANDBOX = config("SSLCOMMERZ_ISSANDBOX", cast=bool, default=True)

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    # DRF exempts APIViews from Django's CSRF check and only re-applies it
    # inside SessionAuthentication, which this API does not use - so without
    # this, no CSRF check runs on /api/ at all. See accounts/csrf.py.
    'accounts.csrf.CsrfCookieAuthMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {'min_length': 8},
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# -----------------------------
# Internationalization
# -----------------------------
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

# -----------------------------
# Static files
# -----------------------------
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Cap request bodies so a large multipart POST cannot exhaust memory.
DATA_UPLOAD_MAX_MEMORY_SIZE = config('DATA_UPLOAD_MAX_MEMORY_SIZE', cast=int, default=10 * 1024 * 1024)
FILE_UPLOAD_MAX_MEMORY_SIZE = DATA_UPLOAD_MAX_MEMORY_SIZE

# -----------------------------
# Celery (Redis)
# -----------------------------
CELERY_BROKER_URL = config('CELERY_BROKER_URL', default='redis://localhost:6379/0')
CELERY_RESULT_BACKEND = config('CELERY_RESULT_BACKEND', default='redis://localhost:6379/0')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'UTC'
# Fail fast if the broker is down so web requests that queue emails aren't held up.
CELERY_BROKER_CONNECTION_TIMEOUT = config('CELERY_BROKER_CONNECTION_TIMEOUT', cast=float, default=2)

CELERY_BEAT_SCHEDULE = {
    'cleanup-failed-uploads': {
        'task': 'videos.tasks.cleanup_failed_uploads',
        'schedule': 86400,  # Daily
    },
    'retry-failed-uploads': {
        'task': 'videos.tasks.retry_failed_uploads',
        'schedule': 3600,  # Hourly
    },
    'flush-expired-jwt-blacklist': {
        'task': 'accounts.tasks.flush_expired_tokens',
        'schedule': 86400,  # Daily
    },
    'engagement-due-reminders': {
        'task': 'engagement.tasks.send_due_reminders',
        'schedule': 3600,  # Hourly
    },
    'engagement-publish-scheduled-announcements': {
        'task': 'engagement.tasks.publish_scheduled_announcements',
        'schedule': 300,  # Every 5 minutes
    },
}

# -----------------------------
# Object storage (Cloudflare R2 / S3-compatible)
# -----------------------------
# Canonical names are AWS_S3_*; the R2_*/BUCKET_NAME spellings are accepted as
# aliases so existing .env files keep working.
AWS_ACCESS_KEY_ID = config('AWS_ACCESS_KEY_ID', default='') or config('R2_ACCESS_KEY_ID', default='')
AWS_SECRET_ACCESS_KEY = config('AWS_SECRET_ACCESS_KEY', default='') or config('R2_SECRET_ACCESS_KEY', default='')
AWS_S3_BUCKET_NAME = config('AWS_S3_BUCKET_NAME', default='') or config('BUCKET_NAME', default='')
AWS_S3_REGION_NAME = config('AWS_S3_REGION_NAME', default='auto')
AWS_S3_ENDPOINT_URL = config('AWS_S3_ENDPOINT_URL', default='') or config('R2_ENDPOINT_URL', default='')
AWS_S3_PRESIGNED_EXPIRY = config('AWS_S3_PRESIGNED_EXPIRY', cast=int, default=3600)
AWS_S3_PUBLIC_URL = (
    config('AWS_S3_PUBLIC_URL', default='') or config('R2_PUBLIC_URL_BASE', default='')
).rstrip('/')

# -----------------------------
# Email (SMTP) / Password reset
# -----------------------------
EMAIL_BACKEND = config('EMAIL_BACKEND', default='django.core.mail.backends.smtp.EmailBackend')
EMAIL_HOST = config('EMAIL_HOST', default='smtp.gmail.com')
EMAIL_PORT = config('EMAIL_PORT', cast=int, default=587)
EMAIL_USE_TLS = config('EMAIL_USE_TLS', cast=bool, default=True)
EMAIL_HOST_USER = config('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD', default='')
DEFAULT_FROM_EMAIL = config('DEFAULT_FROM_EMAIL', default=EMAIL_HOST_USER)

FRONTEND_URL = config('FRONTEND_URL', default='http://localhost:3000').rstrip('/')
PASSWORD_RESET_TIMEOUT = config('PASSWORD_RESET_TIMEOUT', cast=int, default=3600)

# -----------------------------
# Cloudflare Turnstile
# -----------------------------
# No default. Set the Cloudflare *test* secret (1x0000000000000000000000000000000AA)
# in local .env if you want the challenge to always pass during development.
CLOUDFLARE_TURNSTILE_SECRET_KEY = config('CLOUDFLARE_TURNSTILE_SECRET_KEY', default='')

# -----------------------------
# YouTube Data API
# -----------------------------
YOUTUBE_CLIENT_ID = config('YOUTUBE_CLIENT_ID', default='')
YOUTUBE_CLIENT_SECRET = config('YOUTUBE_CLIENT_SECRET', default='')
YOUTUBE_API_KEY = config('YOUTUBE_API_KEY', default='')

# -----------------------------
# Video uploads
# -----------------------------
VIDEO_MAX_FILE_SIZE = config('VIDEO_MAX_FILE_SIZE', cast=int, default=2 * 1024 * 1024 * 1024)
VIDEO_ALLOWED_EXTENSIONS = ['mp4', 'webm', 'mov', 'avi', 'mkv']
VIDEO_ALLOWED_CONTENT_TYPES = [
    'video/mp4',
    'video/webm',
    'video/quicktime',
    'video/x-msvideo',
    'video/x-matroska',
]

# -----------------------------
# Logging
# -----------------------------
LOG_LEVEL = config('LOG_LEVEL', default='DEBUG' if DEBUG else 'INFO')

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {name} {module}:{lineno} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': LOG_LEVEL,
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': LOG_LEVEL,
            'propagate': False,
        },
        'django.request': {
            'handlers': ['console'],
            'level': 'ERROR',
            'propagate': False,
        },
    },
}
