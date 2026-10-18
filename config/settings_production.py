"""Production-oriented settings. Supply secrets only through the process environment."""

import os
from urllib.parse import urlsplit

# Production must use injected environment variables, never the developer's local .env.
os.environ["DJANGO_LOAD_DOTENV"] = "false"

from .settings import *  # noqa: E402,F403


def _required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Production setting {name} is required.")
    return value


def _csv(name):
    return [part.strip() for part in _required(name).split(",") if part.strip()]


def _as_bool(name, default=False):
    value = os.environ.get(name, str(default)).strip().lower()
    if value not in {"1", "true", "yes", "0", "false", "no"}:
        raise RuntimeError(f"{name} must be true or false.")
    return value in {"1", "true", "yes"}


DEBUG = False
SECRET_KEY = _required("DJANGO_SECRET_KEY")
if len(SECRET_KEY) < 50 or SECRET_KEY.lower().startswith(("replace-", "change-me")):
    raise RuntimeError("DJANGO_SECRET_KEY must be a private random value of at least 50 characters.")

ALLOWED_HOSTS = _csv("DJANGO_ALLOWED_HOSTS")
if any("*" in host or host.startswith(".") for host in ALLOWED_HOSTS):
    raise RuntimeError("Wildcard hosts are not allowed in production settings.")

CSRF_TRUSTED_ORIGINS = _csv("DJANGO_CSRF_TRUSTED_ORIGINS")
if any(
    urlsplit(origin).scheme != "https"
    or not urlsplit(origin).netloc
    or "*" in origin
    for origin in CSRF_TRUSTED_ORIGINS
):
    raise RuntimeError("Every DJANGO_CSRF_TRUSTED_ORIGINS entry must be an HTTPS origin.")

DATABASE_NAME = _required("DATABASE_NAME")
DATABASE_USER = _required("DATABASE_USER")
DATABASE_PASSWORD = _required("DATABASE_PASSWORD")
if any(marker in DATABASE_PASSWORD.lower() for marker in ("replace-with", "placeholder", "change-me")):
    raise RuntimeError("DATABASE_PASSWORD still contains a sample placeholder.")
DATABASE_HOST = _required("DATABASE_HOST")
DATABASE_PORT = os.environ.get("DATABASE_PORT", "5432")
DATABASE_SSLMODE = os.environ.get("DATABASE_SSLMODE", "verify-full")
if DATABASE_SSLMODE not in {"verify-ca", "verify-full"}:
    raise RuntimeError("DATABASE_SSLMODE must require TLS certificate verification.")
DATABASE_OPTIONS = {"sslmode": DATABASE_SSLMODE}
if os.environ.get("DATABASE_SSLROOTCERT"):
    DATABASE_OPTIONS["sslrootcert"] = os.environ["DATABASE_SSLROOTCERT"]

try:
    DATABASE_CONN_MAX_AGE = int(os.environ.get("DATABASE_CONN_MAX_AGE", "60"))
except ValueError as exc:
    raise RuntimeError("DATABASE_CONN_MAX_AGE must be an integer number of seconds.") from exc
if DATABASE_CONN_MAX_AGE < 0:
    raise RuntimeError("DATABASE_CONN_MAX_AGE cannot be negative.")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": DATABASE_NAME,
        "USER": DATABASE_USER,
        "PASSWORD": DATABASE_PASSWORD,
        "HOST": DATABASE_HOST,
        "PORT": DATABASE_PORT,
        "CONN_MAX_AGE": DATABASE_CONN_MAX_AGE,
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": DATABASE_OPTIONS,
    }
}

REDIS_URL = _required("REDIS_URL")
REDIS_PARSED_URL = urlsplit(REDIS_URL)
REDIS_SCHEME = REDIS_PARSED_URL.scheme
if not REDIS_PARSED_URL.hostname:
    raise RuntimeError("REDIS_URL must include a Redis host.")
if not REDIS_PARSED_URL.password or any(
    marker in REDIS_PARSED_URL.password.lower()
    for marker in ("replace-with", "placeholder", "change-me")
):
    raise RuntimeError("REDIS_URL must include a real password, not a sample placeholder.")
if REDIS_SCHEME != "rediss" and not (
    REDIS_SCHEME == "redis" and _as_bool("REDIS_ALLOW_PLAINTEXT", False)
):
    raise RuntimeError(
        "Use a rediss:// REDIS_URL in production. Set REDIS_ALLOW_PLAINTEXT=true only "
        "for an isolated local staging Redis instance."
    )
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
        "KEY_PREFIX": os.environ.get("DJANGO_CACHE_KEY_PREFIX", "legends-cbt"),
        "TIMEOUT": 300,
    }
}

SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", "86400"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = _as_bool("DJANGO_HSTS_INCLUDE_SUBDOMAINS", False)
SECURE_HSTS_PRELOAD = _as_bool("DJANGO_HSTS_PRELOAD", False)
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
USE_X_FORWARDED_HOST = False

# Enable this only when a trusted TLS reverse proxy overwrites this header and
# the Django application cannot be reached around that proxy.
if _as_bool("DJANGO_TRUST_X_FORWARDED_PROTO", False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
else:
    SECURE_PROXY_SSL_HEADER = None

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "plain": {"format": "{levelname} {asctime} {name}: {message}", "style": "{"}
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "plain",
        }
    },
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        "django.request": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "django.security": {"handlers": ["console"], "level": "WARNING", "propagate": False},
    },
}
