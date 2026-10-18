# Production preparation and staging guide

This guide prepares deployment work. It does not deploy the application or migrate
the existing SQLite database. Keep using the current development settings and database
unless you intentionally select the separate production settings module.

## Current settings audit

`config/settings.py` is the local development configuration. It currently defaults to
`DEBUG=True`, loads the ignored local `.env`, allows only localhost hosts by default, uses
the in-process LocMem cache, and keeps SQLite as the default database. Secure cookies are
enabled when debug mode is off, but the development settings do not force HTTPS, HSTS, or
trusted CSRF origins. Basic content-type, framing, and referrer headers are configured.

`config/settings_production.py` is a separate, fail-closed template. It disables debug,
does not load `.env`, requires a long secret key, explicit hosts and HTTPS CSRF origins,
PostgreSQL connection values, and a shared Redis URL. It sets secure cookies, HTTPS
redirects, HSTS, production logging, and PostgreSQL TLS defaults. The existing
`db.sqlite3` file is not renamed or replaced by selecting this module.

Set `DJANGO_TRUST_X_FORWARDED_PROTO=true` only when the application is reachable solely
through a trusted reverse proxy that overwrites `X-Forwarded-Proto`. The sample Gunicorn
service listens on loopback. Configure the proxy to validate the host and serve HTTPS,
and forward the original host and HTTPS scheme. If TLS terminates elsewhere, validate
that proxy path before enabling this setting to avoid HTTPS redirect loops or trusting
client-supplied headers.

## Production dependencies and configuration

The isolated production dependencies are listed in `requirements-production.txt`. Install
them into a dedicated virtual environment in the staging/deployment checkout. Do not run
this with the development `.venv` active. For example, from the staging checkout:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-production.txt
```

The existing development virtual environment and SQLite database are not used by these
commands. Do not copy `db.sqlite3` into staging; staging must use a newly provisioned,
empty PostgreSQL database and test-only accounts.

The reviewed PostgreSQL driver pin meets Django 5.2's documented psycopg minimum. Django
5.2 supports PostgreSQL 14 and newer. Confirm the chosen hosting service's PostgreSQL
version and security updates before staging.

The production settings need these environment variables:

- `DJANGO_SETTINGS_MODULE=config.settings_production`
- `DJANGO_LOAD_DOTENV=false`
- A private random `DJANGO_SECRET_KEY` of at least 50 characters
- Exact `DJANGO_ALLOWED_HOSTS` and HTTPS `DJANGO_CSRF_TRUSTED_ORIGINS`
- PostgreSQL name, user, password, host, port, and SSL settings
- `REDIS_URL` using `rediss://` for a TLS-protected Redis service

`deploy/production.env.example` contains names and safe placeholders only. Do not put real
secrets in Git, shell history, unit files, or deployment logs. Create the host file through
the secret manager or a secure console, then restrict it, for example:

```bash
sudo chown root:the-legends /etc/the-legends-cbt.env
sudo chmod 0640 /etc/the-legends-cbt.env
```

Ensure the runtime account is in the file's group. URL-encode special characters in the
Redis username or password. Set PostgreSQL `sslmode=verify-full` and a trusted CA path for
the real hosted service. The example domain and certificate paths are placeholders.

After creating an isolated staging PostgreSQL database, install the pinned dependencies
in the staging checkout's `.venv`, inject the staging environment through the protected
environment-file/secret manager, and run from the staging checkout:

```bash
.venv/bin/python manage.py check --deploy
.venv/bin/python manage.py migrate --plan
.venv/bin/python manage.py migrate
.venv/bin/python manage.py collectstatic --noinput
```

Use a temporary migration credential with the DDL rights required for schema changes.
The Gunicorn service should receive only the application's normal runtime credential;
do not grant schema ownership to a public-facing web process. The settings use the same
variable names for both accounts, so inject the migration values only into the one-time
release command and restore the runtime values before starting the web service.

Run `migrate` only against the intended empty staging database after reviewing its plan.
Do not point these commands at the development SQLite database or a production school
database during this preparation phase. Serve `staticfiles/` through the reverse proxy or
a separately reviewed static-file service; Gunicorn does not serve static files.

## WSGI service and recurring expiry job

Example systemd files are under `deploy/systemd/`. Before use, review the user, group,
installation paths, environment-file permissions, firewall, and proxy. The web unit runs
Gunicorn on `127.0.0.1:8000`; only the HTTPS reverse proxy should be internet-facing. The
worker count is a starting value, not a capacity recommendation.

The expiry timer runs `finalize_expired_attempts` once per minute. It uses the same
PostgreSQL database as the web app and writes stdout/stderr to the system journal. After
installing and adapting the unit files:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now the-legends-cbt-web.service
sudo systemctl enable --now the-legends-cbt-expiry.timer
systemctl status the-legends-cbt-web.service
systemctl list-timers the-legends-cbt-expiry.timer
journalctl -u the-legends-cbt-web.service
journalctl -u the-legends-cbt-expiry.service
```

Alert on failed web or expiry services, repeated database/cache errors, and attempts that
remain overdue. Do not rely on the student browser to finalize an expired attempt.

## Login throttling and cache

Login failures are counted by the login view for each normalized username and client
address. Ten unsuccessful attempts in a 15-minute window produce HTTP 429 with a
`Retry-After` header. The counter uses Django's configured default cache: LocMem in
development (private to each process) and shared Redis in production. Keep Redis private,
require TLS and authentication, and monitor availability. If the cache is unavailable,
sign-in fails closed with HTTP 503 and logs the cache error; exercise that behavior and
shared-worker throttling in staging.

Behind a reverse proxy, make sure `REMOTE_ADDR` reflects the actual client or a trusted,
validated proxy arrangement. The application does not trust arbitrary forwarded-for
headers. Verify that repeated failures sent to different web workers share the same
throttle counter.

The local and manual-test databases use SQLite. SQLite serializes concurrent writes and
does not implement the row-level locks used by attempt finalization and grading. Keep local
SQLite use single-process and low-concurrency; use the configured PostgreSQL deployment
backend for concurrent exam sessions and expiry workers. A longer SQLite busy timeout
would only postpone lock errors and would not provide the locking semantics those workflows
rely on.

## Backup and restore

Back up PostgreSQL regularly to an access-restricted, encrypted location, and periodically
test a restore into a separate database. Avoid placing database passwords in command-line
arguments. Use a protected `PGPASSFILE` with mode `0600` or the hosting provider's secret
injection, and keep backups separate from the application host when possible.

Example custom-format backup after configuring `PGHOST`, `PGPORT`, `PGUSER`, `PGDATABASE`,
and `PGPASSFILE` in the protected environment:

```bash
umask 077
pg_dump --format=custom --file="$BACKUP_DIR/legends-$(date -u +%Y%m%dT%H%M%SZ).dump" "$PGDATABASE"
```

Encrypt the file before moving it to backup storage. Retain encryption keys separately.
For a restore drill, create a new empty database, then restore into that database only:

```bash
createdb --template=template0 legends_cbt_restore_drill
pg_restore --no-owner --dbname=legends_cbt_restore_drill "$BACKUP_FILE"
```

Run checks and a small verification query against the restore drill. Never use
`--clean`, and never restore over the live database as part of a drill. Define retention,
recovery point, and recovery time objectives with the school before deployment.

To preserve a live SQLite snapshot safely, use SQLite's online backup API rather than
copying the database file while the app may be writing:

```bash
python - <<'PY'
import sqlite3

source = sqlite3.connect("db.sqlite3")
backup = sqlite3.connect("/secure/backup/the-legends-cbt.sqlite3")
source.backup(backup)
backup.close()
source.close()
PY
```

Protect the backup directory and do not commit it. This procedure does not migrate, reset,
or replace the current database.

## PostgreSQL concurrency test plan

`exams/test_postgres_concurrency.py` contains a real two-request race test. It starts two
independent Django clients at the same barrier and submits one attempt concurrently. The
test asserts both requests finish, the attempt is finalized once, and exactly one result is
created. It is skipped unless the configured backend supports row-level
`SELECT FOR UPDATE`; SQLite does not meet that condition.

For the isolated local PostgreSQL settings, role/database checks, and explicit test command,
see [`postgres-testing.md`](postgres-testing.md). The Django test runner creates and
destroys its separate test database; confirm that database is disposable before invoking it.
Never use production credentials or a database containing school records. Repeat the race
test under realistic worker counts and include concurrent answer-save versus submit, and
expiry-job versus submit, before making a production concurrency claim. PostgreSQL tests
have not yet been run in this environment.

## Error handling and access review

Production settings disable detailed debug pages and send warnings to stderr, which
systemd captures in the journal. Configure log retention, monitoring, and alert routing on
the host. Add an error-monitoring service only after the school approves its privacy and
data-retention terms; avoid collecting passwords, PINs, answer payloads, or unnecessary
student identifiers in logs.

Role and object permissions are tested in the application. Production administration still
needs named staff accounts, least-privilege Django model permissions, protected admin URL
access (VPN or IP allowlist where practical), strong password policy, and an approved
multi-factor authentication approach. Django Admin currently has no MFA integration in
this project.

## Staging checklist

- [ ] Choose a staging host, DNS name, TLS certificate, reverse proxy, and network policy.
- [ ] Provision separate PostgreSQL and Redis services with private networking and TLS.
- [ ] Create a DML-only PostgreSQL runtime role and separate migration/test roles with least privilege; keep credentials in a secret manager.
- [ ] Install reviewed dependencies, run `check --deploy`, and resolve every warning.
- [ ] Apply migrations only to a fresh staging database and collect static assets.
- [ ] Create test-only administrator, teacher, and student accounts; do not import real student data.
- [ ] Verify login throttling across multiple workers and Redis outage handling.
- [ ] Run the full suite and PostgreSQL-only concurrency tests.
- [ ] Exercise backup and restore drills and verify the expiry timer and its journal logs.
- [ ] Check HTTPS redirects, cookies, host validation, CSRF origins, HSTS, static files, error pages, and admin restrictions.
- [ ] Review monitoring, alerting, retention, privacy, and recovery objectives with the school.

## Remaining production blockers

- No PostgreSQL or Redis server is provisioned here; production drivers are specified but not
  installed in the development virtual environment.
- `check --deploy` and PostgreSQL-specific concurrency tests still need to run in staging
  with the production dependencies and realistic TLS/proxy configuration.
- No hosting provider, DNS, certificate, reverse proxy, deployment account, firewall, or
  monitoring/alert service has been selected or configured.
- Backup scheduling, encrypted off-host retention, restore drills, and recovery objectives
  are documented but not configured or exercised.
- Admin MFA, school-approved privacy retention, operational alert routing, and an authorized
  staging administrator process remain decisions for the school.
- No public deployment, real-data migration, or live service has been performed.
