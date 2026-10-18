# Isolated PostgreSQL testing

SQLite remains the default database. PostgreSQL tests use
`config.settings_postgres_test`, which requires all five `POSTGRES_TEST_*` values and
refuses a database name or role other than `legends_cbt_test` and
`legends_cbt_test_user`. It uses the local in-memory cache and does not load the
production Redis or TLS settings.

Install the test dependencies in the project virtual environment if needed:

```bash
.venv/bin/pip install -r requirements-test.txt
```

Add these settings to the ignored local `.env` file, or inject them into the process
environment. Enter the password locally; never put a real value in documentation or Git:

```dotenv
POSTGRES_TEST_NAME=legends_cbt_test
POSTGRES_TEST_USER=legends_cbt_test_user
POSTGRES_TEST_PASSWORD=<set-the-local-test-password>
POSTGRES_TEST_HOST=127.0.0.1
POSTGRES_TEST_PORT=5432
```

## Provisioning and safety

No PostgreSQL role or database was created by this project setup. Check their status
through an authorized PostgreSQL administrator connection before provisioning anything:

```sql
SELECT rolname FROM pg_roles WHERE rolname = 'legends_cbt_test_user';
SELECT datname FROM pg_database WHERE datname IN
  ('legends_cbt_test', 'test_legends_cbt_test');
```

Only create what is confirmed missing. The test role must be a non-superuser and needs
`CREATEDB` for Django's normal test runner to create its isolated test database. With an
administrator `psql` session, a local disposable setup can be provisioned as follows;
set the role password interactively with `\password` rather than putting it in a command:

```sql
CREATE ROLE legends_cbt_test_user LOGIN CREATEDB;
\password legends_cbt_test_user
CREATE DATABASE legends_cbt_test OWNER legends_cbt_test_user;
```

Do not run a `CREATE` statement if that object already exists. Do not point these settings
at production, student data, or any database whose contents are not disposable.

## Verify and run

First run the read-only connectivity check. It connects to the configured
`legends_cbt_test` database and verifies the server-reported database, role, and that the
role is a non-superuser with the `CREATEDB` privilege needed by Django's test runner. It
does not change rows or schema:

```bash
DJANGO_SETTINGS_MODULE=config.settings_postgres_test \
  .venv/bin/python manage.py check_postgres_test_db
```

The Django test runner uses the separate, explicitly named
`test_legends_cbt_test` database. Before running tests, confirm that database does not
exist or that its contents are disposable: Django creates it, applies migrations, and
destroys it at the end of the run. Do not run the test command if that database contains
anything to preserve. No `migrate` command against `legends_cbt_test` is needed for the
test runner.

After that separate safety review, run the PostgreSQL concurrency test with:

```bash
DJANGO_SETTINGS_MODULE=config.settings_postgres_test \
  .venv/bin/python manage.py test exams.test_postgres_concurrency --verbosity 2
```

The normal test command remains SQLite-backed:

```bash
.venv/bin/python manage.py test
```

The PostgreSQL command is explicit about the settings module and cannot silently fall
back to `db.sqlite3`. The PostgreSQL concurrency test is skipped on SQLite because SQLite
does not support the row-level locking behavior it exercises.
