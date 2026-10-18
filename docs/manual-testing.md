# Local manual testing

This optional settings module uses an isolated local manual-test environment. It uses
`/tmp/the-legends-cbt-manual-test.sqlite3`; it does not use or migrate the project's
`db.sqlite3`. It runs only on the local computer. Do not use these settings for staging or
production.

Keep this database and the development database. Do not delete, reset, replace, or flush
either one. The setup command below refuses to run if the manual-test database file does
not already exist or if the selected settings point anywhere else. Back up the databases
before any operation that could change their data.

The normal development settings continue to use `.env` and `db.sqlite3`; production
settings continue to use their separate PostgreSQL configuration. The manual settings
import the normal application configuration, then override the database and local HTTP
settings.

## Prepare the manual-test database

The preparation command explicitly requires the manual-test settings, confirms the fixed
database path, applies only pending migrations, runs Django checks, checks migration drift,
and verifies the configured user table and session table. It never creates or resets a
database. Run it from the project directory:

```bash
DJANGO_SETTINGS_MODULE=config.settings_manual_test \
.venv/bin/python manage.py prepare_manual_test
```

It is safe to run this command again when the database is already current. It does not
create accounts or school records. Create a test administrator only if needed:

```bash
DJANGO_SETTINGS_MODULE=config.settings_manual_test .venv/bin/python manage.py createsuperuser
```

`createsuperuser` prompts for a username and password; choose test-only credentials. The
account is stored only in the temporary database. Do not use real student or staff data.

## Start local manual testing

Start the server bound to loopback, not the network:

```bash
DJANGO_SETTINGS_MODULE=config.settings_manual_test \
.venv/bin/python manage.py runserver 127.0.0.1:8000
```

Open <http://127.0.0.1:8000/> in a browser on the same computer. Stop the server with
`Ctrl+C`. Do not change the bind address to `0.0.0.0` or forward this port.

## Browser testing with a separate copy of development records

For end-to-end browser testing, use `config.settings_e2e_test`. It points to
`/tmp/the-legends-cbt-e2e-test.sqlite3`, a separate SQLite backup copy of the development
database. The copy was verified before migrations, then only its pending migrations were
applied. The original `db.sqlite3` and the manual-test database are separate and are not
used by this server. Changes made while browser testing are stored only in the E2E copy.

The E2E file contains copies of the existing accounts and school/exam records. Treat it as
sensitive, keep it on this computer, and do not share it. The E2E database already has its
migrations applied. Do not copy over it or run `flush` or reset commands.

Before starting the server, verify the selected settings and path. This command exits with
an error if the file is missing or the settings point somewhere else:

```bash
DJANGO_SETTINGS_MODULE=config.settings_e2e_test \
.venv/bin/python manage.py shell -c 'from pathlib import Path; from django.conf import settings; actual = Path(settings.DATABASES["default"]["NAME"]).resolve(strict=True); expected = Path("/tmp/the-legends-cbt-e2e-test.sqlite3"); print(f"Settings: {settings.SETTINGS_MODULE}"); print(f"Database: {actual}"); raise SystemExit(0 if settings.SETTINGS_MODULE == "config.settings_e2e_test" and actual == expected.resolve() else 1)'
```

Then start the local server against the E2E copy:

```bash
DJANGO_SETTINGS_MODULE=config.settings_e2e_test \
.venv/bin/python manage.py runserver 127.0.0.1:8000
```

Open <http://127.0.0.1:8000/> and stop the server with `Ctrl+C`. Use the existing account
credentials you already have; this setup did not create or reset accounts. To verify the
E2E schema without changing it, run this after the server is stopped:

```bash
DJANGO_SETTINGS_MODULE=config.settings_e2e_test \
.venv/bin/python manage.py check
DJANGO_SETTINGS_MODULE=config.settings_e2e_test \
.venv/bin/python manage.py migrate --check
```

If `/tmp/the-legends-cbt-e2e-test.sqlite3` is ever missing or you need a fresh copy, stop
and make a new copy only after confirming the destination does not already exist. Never
copy over the existing development or manual-test databases.

To rerun the automated authentication, integrated exam, and results checks without changing
the E2E records, run:

```bash
DJANGO_SETTINGS_MODULE=config.settings_e2e_test \
.venv/bin/python manage.py test core.test_workflow accounts.tests.AuthenticationTests results.tests
```

Django runs these tests against a separate in-memory test database, not the E2E copy.
