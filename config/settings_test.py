"""
Settings for the automated test suite: in-memory SQLite, fast hashing, no
external services. Usage: `pytest` (see pytest.ini).
"""
import os

for key, value in {
    "SECRET_KEY": "test-secret-key-not-for-production",
    "DEBUG": "False",
    "DB_NAME": "test",
    "DB_USER": "test",
    "DB_PASSWORD": "test",
}.items():
    os.environ.setdefault(key, value)

from config.settings import *  # noqa: E402,F401,F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
SECURE_SSL_REDIRECT = False
CELERY_TASK_ALWAYS_EAGER = True
TURNSTILE_SECRET_KEY = ""

REST_FRAMEWORK = {
    **REST_FRAMEWORK,  # noqa: F405
    "DEFAULT_THROTTLE_CLASSES": [],
}
