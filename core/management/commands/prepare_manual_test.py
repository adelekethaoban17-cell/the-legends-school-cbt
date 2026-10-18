"""Safely apply migrations to the dedicated local manual-test database."""

import os
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import BaseCommand, call_command
from django.core.management.base import CommandError
from django.db import connection


EXPECTED_SETTINGS_MODULE = "config.settings_manual_test"
EXPECTED_DATABASE_PATH = Path("/tmp/the-legends-cbt-manual-test.sqlite3")


class Command(BaseCommand):
    help = "Check and prepare the existing isolated manual-test SQLite database."

    def handle(self, *args, **options):
        selected_settings = os.environ.get("DJANGO_SETTINGS_MODULE", "")
        configured_name = settings.DATABASES["default"]["NAME"]
        try:
            actual_path = Path(configured_name).resolve(strict=True)
            expected_path = EXPECTED_DATABASE_PATH.resolve()
        except (OSError, TypeError) as exc:
            raise CommandError(
                "The manual-test database must already exist as a regular file. "
                "This command never creates or replaces a database."
            ) from exc

        if selected_settings != EXPECTED_SETTINGS_MODULE:
            raise CommandError(
                f"Select {EXPECTED_SETTINGS_MODULE} explicitly before running this command."
            )
        if actual_path != expected_path:
            raise CommandError(
                "Refusing to change the database: expected "
                f"{expected_path}, but settings select {actual_path}."
            )
        if not actual_path.is_file():
            raise CommandError("The selected manual-test database is not a regular file.")

        self.stdout.write(f"Settings module: {selected_settings}")
        self.stdout.write(f"Database path: {actual_path}")
        call_command("check", stdout=self.stdout)

        # This only applies pending migrations. It never drops or resets tables.
        call_command("migrate", interactive=False, stdout=self.stdout)

        call_command("check", stdout=self.stdout)
        call_command("migrate", check_unapplied=True, interactive=False, stdout=self.stdout)
        call_command("makemigrations", check=True, dry_run=True, stdout=self.stdout)

        required_tables = {
            get_user_model()._meta.db_table,
            "django_session",
        }
        actual_tables = set(connection.introspection.table_names())
        missing_tables = sorted(required_tables - actual_tables)
        if missing_tables:
            raise CommandError(
                "Database setup finished, but required tables are missing: "
                + ", ".join(missing_tables)
            )

        self.stdout.write(
            self.style.SUCCESS(
                "Manual-test database is ready. Required tables: "
                + ", ".join(sorted(required_tables))
            )
        )
