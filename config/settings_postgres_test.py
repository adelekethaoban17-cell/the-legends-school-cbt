"""Isolated local PostgreSQL settings for tests; SQLite remains the default."""

import os

from .settings import *  # noqa: F403


_EXPECTED_DATABASE = "legends_cbt_test"
_EXPECTED_USER = "legends_cbt_test_user"


def _required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(
            f"{name} is required when using config.settings_postgres_test."
        )
    return value


POSTGRES_TEST_DATABASE_NAME = _required("POSTGRES_TEST_NAME")
POSTGRES_TEST_DATABASE_USER = _required("POSTGRES_TEST_USER")
POSTGRES_TEST_DATABASE_PASSWORD = _required("POSTGRES_TEST_PASSWORD")
POSTGRES_TEST_DATABASE_HOST = _required("POSTGRES_TEST_HOST")

if POSTGRES_TEST_DATABASE_NAME != _EXPECTED_DATABASE:
    raise RuntimeError(f"POSTGRES_TEST_NAME must be exactly {_EXPECTED_DATABASE}.")
if POSTGRES_TEST_DATABASE_USER != _EXPECTED_USER:
    raise RuntimeError(f"POSTGRES_TEST_USER must be exactly {_EXPECTED_USER}.")
if POSTGRES_TEST_DATABASE_HOST not in {"localhost", "127.0.0.1", "::1"}:
    raise RuntimeError("POSTGRES_TEST_HOST must identify this machine's loopback interface.")

try:
    POSTGRES_TEST_DATABASE_PORT = int(_required("POSTGRES_TEST_PORT"))
except ValueError as exc:
    raise RuntimeError("POSTGRES_TEST_PORT must be an integer from 1 to 65535.") from exc
if not 1 <= POSTGRES_TEST_DATABASE_PORT <= 65535:
    raise RuntimeError("POSTGRES_TEST_PORT must be an integer from 1 to 65535.")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": POSTGRES_TEST_DATABASE_NAME,
        "USER": POSTGRES_TEST_DATABASE_USER,
        "PASSWORD": POSTGRES_TEST_DATABASE_PASSWORD,
        "HOST": POSTGRES_TEST_DATABASE_HOST,
        "PORT": str(POSTGRES_TEST_DATABASE_PORT),
        "CONN_MAX_AGE": 0,
        # Django tests use this separate, disposable DB and never the configured DB above.
        "TEST": {"NAME": "test_legends_cbt_test"},
    }
}

# The common settings use Django's local in-memory cache by default. Keep that explicit
# here so tests never depend on the production Redis configuration.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "legends-cbt-postgres-tests",
    }
}
