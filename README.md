# THE LEGENDS SCHOOL CBT

Fresh Django project for the school's computer-based testing platform.

## Phase checklist

- [x] Phase 1: environment, project scaffold, five Django apps, local settings, Git setup, and initial system check.
- [x] Phase 2: accounts, roles, authentication, and permissions.
- [x] Phase 3: academic records and teacher assignments.
- [x] Phase 4: examination and question management.
- [x] Phase 5: student CBT attempts and answer saving.
- [x] Phase 6: automatic grading, controlled result publication, and reporting.
- [x] Phase 7: cross-app integration and end-to-end verification.
- [x] Phase 8 preparation: production settings, operations, backups, and staging plan (awaiting review).
- [ ] Phase 9: deployment execution and production-data migration (requires separate approval).

The public homepage is Django-rendered. Accounts, academic records, and exam setup are
managed through Django Admin. Students can take eligible exams, resume saved attempts,
and see their results after an administrator publishes them.

## Development setup

Python 3.13 and Django 5.2.16 are used. Copy `.env.example` to `.env`, then replace
`DJANGO_SECRET_KEY` with a private random value. `.env` is ignored by Git.

```bash
cd ~/the-legends-cbt
source .venv/bin/activate
python manage.py check
python manage.py runserver
```

Open <http://127.0.0.1:8000/> in a browser. Stop the server with Ctrl+C.

The environment used to create this scaffold had Django 5.2.16 available system-wide,
and PyPI access was unavailable at that time. The current `.venv` is isolated from system
packages and contains the pinned Django dependency locally. Check with
`python -m django --version` while the venv is active.

## Accounts and academic records

There is no public self-registration. An authorized school administrator creates users
in Django Admin; accounts receive a student profile by default, and authorized staff can
assign teacher or administrator roles. Students can sign in using their username or
registration number. Login attempts are limited per identifier and IP, and sign-out uses
a CSRF-protected POST request.

The academic models cover sessions, terms, JSS1–JSS3 levels, class arms, subjects,
teacher assignments, and student enrollments. JSS1, JSS2, and JSS3 levels are inserted by
a data migration. Create the school's actual sessions, terms, arms, subjects, accounts,
assignments, and enrollments in `/admin/`; no school-specific records or accounts were
fabricated. Academic Admin pages require the administrator role and Django model
permissions (or superuser access).

Run automated tests with:

```bash
python manage.py test
```

## Examination setup

Authorized teachers can manage exams only for their own teaching assignments; authorized
administrators can manage all exams. Create an exam as a draft, add its multiple-choice
questions (four distinct options and one correct option), then use the Admin action to
publish it. A published exam's content is frozen; it can be closed through the Admin action.
Publishing requires at least one question, a pass mark no greater than available marks, and
a duration that fits between the scheduled opening and closing times. Questions and correct
answers are currently available to authorized staff in Django Admin only. Student exam
access is available to students with an active enrollment in the matching class and term.
One attempt is allowed per student and exam. Responses are saved per question, and saved
answers and review marks are restored on resume.

An attempt deadline is stored by the server as the earlier of the exam closing time and the
student's start time plus its duration. The browser countdown uses the server-calculated
remaining time and cannot extend the server deadline. A temporarily disconnected browser
keeps pending choices locally and retries them; the server remains the source of truth.

## Grading and results

Submitted attempts are graded on the server using each question's stored correct option and
mark value. The result stores correct, incorrect, and unanswered counts, marks, percentage,
and pass/fail status. Result scores cannot be edited through the application. Administrators
publish or withhold results in Django Admin; students can see only published results belonging
to their own account. Teachers can review summaries and download CSV files only for exams tied
to their own teaching assignments. CSV text cells are protected against spreadsheet formula
execution.

An attempt that expires while its student is away from the site is finalized by the scheduled
management command. Run it manually with:

```bash
python manage.py finalize_expired_attempts
```

For ongoing use, configure cron or a systemd timer to run this command periodically (for
example, once per minute). The command is safe to repeat and processes overdue attempts and
closed exams in batches. This development project does not configure a host scheduler.

## Database

SQLite is the development default. PostgreSQL connection settings are prepared in
`config/settings_production.py` and `deploy/production.env.example`; install the separate
production requirements in a deployment environment. See
[`docs/production-readiness.md`](docs/production-readiness.md) for HTTPS settings, scheduled
expiry processing, backups, staging checks, and remaining blockers. No private student data
or production secrets should be committed.

For isolated local PostgreSQL tests, use `config.settings_postgres_test`; SQLite remains the
default for development and the ordinary test suite. Configuration, safe provisioning,
connectivity checks, and the PostgreSQL concurrency-test command are documented in
[`docs/postgres-testing.md`](docs/postgres-testing.md).
