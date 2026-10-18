"""Disposable local manual-testing settings. Never use for deployment."""

from pathlib import Path

from .settings import *  # noqa: F403

# Keep this environment restricted to a browser on this computer.
DEBUG = True
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
CSRF_TRUSTED_ORIGINS = []

# This fixed /tmp database is separate from the development db.sqlite3.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": Path("/tmp/the-legends-cbt-manual-test.sqlite3"),
    }
}

# Local HTTP is needed for localhost testing; do not bind the server to a public interface.
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
SECURE_SSL_REDIRECT = False
SECURE_HSTS_SECONDS = 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
SECURE_PROXY_SSL_HEADER = None
USE_X_FORWARDED_HOST = False
