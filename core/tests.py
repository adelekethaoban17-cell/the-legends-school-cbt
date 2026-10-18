import io
import os
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import MagicMock, patch
from pathlib import Path

from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings

from config.settings import load_local_env


class StaticAssetURLTests(SimpleTestCase):
    def test_shared_static_assets_are_root_relative_on_nested_student_page(self):
        request = RequestFactory().get("/accounts/student/")
        request.user = AnonymousUser()

        html = render_to_string(
            "accounts/dashboard.html",
            {"role": "student"},
            request=request,
        )

        self.assertIn('href="/static/core/css/school.css"', html)
        self.assertIn('src="/static/core/images/school-logo.png"', html)


class ErrorPageTests(SimpleTestCase):
    @override_settings(DEBUG=False)
    def test_unknown_route_uses_safe_404_page(self):
        response = Client().get("/not-a-real-page/")
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "We could not find that page", status_code=404)
        self.assertNotContains(response, "Traceback", status_code=404)

    def test_error_handlers_do_not_render_exception_details(self):
        from core.views import bad_request, page_not_found, permission_denied, server_error

        request = RequestFactory().get("/")
        for handler, status, secret in (
            (bad_request, 400, "private-request-value"),
            (permission_denied, 403, "private-permission-value"),
            (page_not_found, 404, "private-path-value"),
        ):
            with self.subTest(status=status):
                response = handler(request, Exception(secret))
                self.assertEqual(response.status_code, status)
                self.assertNotIn(secret.encode(), response.content)
        response = server_error(request)
        self.assertEqual(response.status_code, 500)

    def test_csrf_failure_hides_framework_diagnostic(self):
        from core.views import csrf_failure

        request = RequestFactory().post("/accounts/login/")
        response = csrf_failure(request, "sensitive CSRF diagnostic")
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "sensitive CSRF diagnostic", status_code=403)


class LocalEnvironmentLoadingTests(SimpleTestCase):
    def test_process_environment_takes_precedence_over_dotenv(self):
        process_key = "LEGENDS_CBT_DOTENV_PROCESS_PRECEDENCE_TEST"
        file_key = "LEGENDS_CBT_DOTENV_FILE_VALUE_TEST"
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                f"{process_key}=from-file\n{file_key}=from-file\n", encoding="utf-8"
            )
            with patch.dict(
                os.environ,
                {"DJANGO_LOAD_DOTENV": "true", process_key: "from-process"},
            ):
                load_local_env(env_file)
                self.assertEqual(os.environ[process_key], "from-process")
                self.assertEqual(os.environ[file_key], "from-file")

    def test_dotenv_loading_can_be_disabled(self):
        file_key = "LEGENDS_CBT_DOTENV_DISABLED_TEST"
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(f"{file_key}=from-file\n", encoding="utf-8")
            with patch.dict(os.environ, {"DJANGO_LOAD_DOTENV": "false"}):
                load_local_env(env_file)
                self.assertNotIn(file_key, os.environ)

    def test_postgres_settings_load_dotenv_before_required_values(self):
        source_config = Path(__file__).resolve().parent.parent / "config"
        required_names = (
            "DJANGO_SECRET_KEY",
            "POSTGRES_TEST_NAME",
            "POSTGRES_TEST_USER",
            "POSTGRES_TEST_PASSWORD",
            "POSTGRES_TEST_HOST",
            "POSTGRES_TEST_PORT",
        )

        with tempfile.TemporaryDirectory() as directory:
            project_dir = Path(directory)
            config_dir = project_dir / "config"
            config_dir.mkdir()
            for filename in ("__init__.py", "settings.py", "settings_postgres_test.py"):
                shutil.copyfile(source_config / filename, config_dir / filename)

            (project_dir / ".env").write_text(
                "DJANGO_SECRET_KEY=dotenv-test-key\n"
                "POSTGRES_TEST_NAME=legends_cbt_test\n"
                "POSTGRES_TEST_USER=legends_cbt_test_user\n"
                "POSTGRES_TEST_PASSWORD=dotenv-test-password\n"
                "POSTGRES_TEST_HOST=127.0.0.1\n"
                "POSTGRES_TEST_PORT=5432\n",
                encoding="utf-8",
            )

            child_env = os.environ.copy()
            for name in required_names:
                child_env.pop(name, None)
            child_env["DJANGO_LOAD_DOTENV"] = "true"
            child_env["PYTHONPATH"] = os.pathsep.join(
                [str(project_dir), child_env.get("PYTHONPATH", "")]
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from config.settings_postgres_test import DATABASES; "
                    "assert DATABASES['default']['NAME'] == 'legends_cbt_test'",
                ],
                cwd=project_dir,
                env=child_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=10,
            )

        self.assertEqual(
            result.returncode,
            0,
            "PostgreSQL test settings did not load required values from .env before validation.",
        )


class DatabaseConnectivityTests(TestCase):
    def test_default_database_accepts_read_only_query(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            self.assertEqual(cursor.fetchone()[0], 1)


class PostgresTestDatabaseCommandTests(SimpleTestCase):
    @patch("core.management.commands.check_postgres_test_db.connection")
    @override_settings(
        POSTGRES_TEST_DATABASE_NAME="legends_cbt_test",
        POSTGRES_TEST_DATABASE_USER="legends_cbt_test_user",
    )
    def test_reports_success_only_for_expected_database_identity(self, mocked_connection):
        mocked_connection.vendor = "postgresql"
        cursor = MagicMock()
        cursor.__enter__.return_value.fetchone.return_value = (
            "legends_cbt_test",
            "legends_cbt_test_user",
            False,
            True,
        )
        mocked_connection.cursor.return_value = cursor
        output = io.StringIO()

        call_command("check_postgres_test_db", stdout=output, no_color=True)

        cursor.__enter__.return_value.execute.assert_called_once_with(
            "SELECT current_database(), current_user, role.rolsuper, role.rolcreatedb "
            "FROM pg_roles AS role WHERE role.rolname = current_user"
        )
        self.assertEqual(
            output.getvalue().strip(), "PostgreSQL test database connection verified."
        )

    @patch("core.management.commands.check_postgres_test_db.connection")
    def test_refuses_non_postgresql_database(self, mocked_connection):
        mocked_connection.vendor = "sqlite"

        with self.assertRaisesMessage(CommandError, "Use config.settings_postgres_test"):
            call_command("check_postgres_test_db", stdout=io.StringIO())

    @patch("core.management.commands.check_postgres_test_db.connection")
    @override_settings(
        POSTGRES_TEST_DATABASE_NAME="legends_cbt_test",
        POSTGRES_TEST_DATABASE_USER="legends_cbt_test_user",
    )
    def test_rejects_unexpected_connected_identity(self, mocked_connection):
        mocked_connection.vendor = "postgresql"
        cursor = MagicMock()
        cursor.__enter__.return_value.fetchone.return_value = (
            "some_other_database",
            "legends_cbt_test_user",
            False,
            True,
        )
        mocked_connection.cursor.return_value = cursor

        with self.assertRaisesMessage(CommandError, "does not match"):
            call_command("check_postgres_test_db", stdout=io.StringIO())

    @patch("core.management.commands.check_postgres_test_db.connection")
    @override_settings(
        POSTGRES_TEST_DATABASE_NAME="legends_cbt_test",
        POSTGRES_TEST_DATABASE_USER="legends_cbt_test_user",
    )
    def test_rejects_superuser_role(self, mocked_connection):
        mocked_connection.vendor = "postgresql"
        cursor = MagicMock()
        cursor.__enter__.return_value.fetchone.return_value = (
            "legends_cbt_test",
            "legends_cbt_test_user",
            True,
            True,
        )
        mocked_connection.cursor.return_value = cursor

        with self.assertRaisesMessage(CommandError, "must not be a superuser"):
            call_command("check_postgres_test_db", stdout=io.StringIO())

    @patch("core.management.commands.check_postgres_test_db.connection")
    @override_settings(
        POSTGRES_TEST_DATABASE_NAME="legends_cbt_test",
        POSTGRES_TEST_DATABASE_USER="legends_cbt_test_user",
    )
    def test_requires_createdb_privilege_for_django_test_runner(self, mocked_connection):
        mocked_connection.vendor = "postgresql"
        cursor = MagicMock()
        cursor.__enter__.return_value.fetchone.return_value = (
            "legends_cbt_test",
            "legends_cbt_test_user",
            False,
            False,
        )
        mocked_connection.cursor.return_value = cursor

        with self.assertRaisesMessage(CommandError, "needs CREATEDB"):
            call_command("check_postgres_test_db", stdout=io.StringIO())
