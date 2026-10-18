"""Verify connectivity and identity for the isolated PostgreSQL test database."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection


class Command(BaseCommand):
    help = "Check the configured isolated PostgreSQL test database without modifying it."

    def handle(self, *args, **options):
        if connection.vendor != "postgresql":
            raise CommandError(
                "Use config.settings_postgres_test to check the PostgreSQL test database."
            )

        expected_database = getattr(settings, "POSTGRES_TEST_DATABASE_NAME", None)
        expected_user = getattr(settings, "POSTGRES_TEST_DATABASE_USER", None)
        if not expected_database or not expected_user:
            raise CommandError("The dedicated PostgreSQL test settings are not active.")

        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT current_database(), current_user, role.rolsuper, role.rolcreatedb "
                    "FROM pg_roles AS role WHERE role.rolname = current_user"
                )
                (
                    actual_database,
                    actual_user,
                    is_superuser,
                    can_create_databases,
                ) = cursor.fetchone()
        except DatabaseError:
            raise CommandError(
                "Could not connect to the configured PostgreSQL test database. "
                "Check that the local server, role, database, and credentials are configured."
            ) from None

        if (actual_database, actual_user) != (expected_database, expected_user):
            raise CommandError(
                "The connected PostgreSQL database identity does not match the "
                "dedicated test settings."
            )
        if is_superuser:
            raise CommandError("The configured PostgreSQL test role must not be a superuser.")
        if not can_create_databases:
            raise CommandError(
                "The test role needs CREATEDB so Django can create its isolated test database."
            )

        self.stdout.write(self.style.SUCCESS("PostgreSQL test database connection verified."))
