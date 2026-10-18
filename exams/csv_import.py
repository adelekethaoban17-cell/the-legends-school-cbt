"""Validation and private staging for question-bank CSV imports."""

import csv
import io
import os
import stat
import tempfile
import uuid
from pathlib import Path

from django.conf import settings
from django.core import signing
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import BankQuestion

MAX_UPLOAD_BYTES = 1024 * 1024
MAX_IMPORT_ROWS = 500
MAX_QUESTION_TEXT_LENGTH = 10_000
STAGING_TOKEN_SALT = "exams.question-bank-csv-import"
STAGING_MAX_AGE = 60 * 60
CSV_HEADERS = (
    "topic",
    "difficulty",
    "question_text",
    "option_a",
    "option_b",
    "option_c",
    "option_d",
    "correct_option",
    "default_marks",
)


class CSVImportError(Exception):
    """A user-displayable error for an import preview or confirmation."""


def _staging_dir():
    configured = getattr(settings, "QUESTION_BANK_IMPORT_TMP_DIR", None)
    return Path(configured or Path(tempfile.gettempdir()) / "legends-cbt-question-imports")


def _prepare_staging_dir():
    directory = _staging_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = os.lstat(directory)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise OSError("Question import staging directory is not a private application directory.")
    os.chmod(directory, 0o700)
    return directory


def _safe_csv_cell(value):
    value = str(value)
    if value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def template_csv_bytes():
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(CSV_HEADERS)
    writer.writerow(
        tuple(map(_safe_csv_cell, (
            "Algebra",
            "easy",
            "What is 2 + 2?",
            "3",
            "4",
            "5",
            "6",
            "B",
            "1",
        )))
    )
    return output.getvalue().encode("utf-8")


def _error_messages(exc):
    if hasattr(exc, "message_dict"):
        return [message for messages in exc.message_dict.values() for message in messages]
    if hasattr(exc, "messages"):
        return list(exc.messages)
    return [str(exc)]


def parse_question_csv(contents, *, subject, class_level, created_by):
    """Parse and validate the complete CSV without writing question records."""
    if len(contents) > MAX_UPLOAD_BYTES:
        raise CSVImportError("The CSV file is larger than the 1 MB limit.")
    try:
        text = contents.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise CSVImportError("The file must be valid UTF-8 text.") from exc
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        headers = next(reader, None)
        if headers is None or not any(cell.strip() for cell in headers):
            raise CSVImportError("The CSV file is empty. Add the required header row and questions.")
        normalized_headers = [header.strip().lower() for header in headers]
        if len(set(normalized_headers)) != len(normalized_headers):
            raise CSVImportError("The CSV header contains duplicate column names.")
        missing = [header for header in CSV_HEADERS if header not in normalized_headers]
        unexpected = [header for header in normalized_headers if header not in CSV_HEADERS]
        if missing:
            raise CSVImportError("Missing required columns: " + ", ".join(missing) + ".")
        if unexpected:
            raise CSVImportError("Unexpected columns: " + ", ".join(unexpected) + ".")
        positions = {header: normalized_headers.index(header) for header in CSV_HEADERS}
        records = []
        row_count = 0
        for line_number, cells in enumerate(reader, start=2):
            if not cells or not any(cell.strip() for cell in cells):
                continue
            row_count += 1
            if row_count > MAX_IMPORT_ROWS:
                raise CSVImportError(
                    f"The file has more than {MAX_IMPORT_ROWS} question rows. Split it into smaller files."
                )
            errors = []
            if len(cells) != len(normalized_headers):
                records.append(
                    {
                        "line": line_number,
                        "values": {},
                        "errors": [
                            f"Expected {len(normalized_headers)} columns but found {len(cells)}."
                        ],
                    }
                )
                continue
            values = {header: cells[index].strip() for header, index in positions.items()}
            if any("\x00" in value for value in values.values()):
                errors.append("Question fields cannot contain a NUL character.")
            if len(values["topic"]) > 80:
                errors.append("Topic must be 80 characters or fewer.")
            if len(values["question_text"]) > MAX_QUESTION_TEXT_LENGTH:
                errors.append(
                    f"Question text must be {MAX_QUESTION_TEXT_LENGTH} characters or fewer."
                )
            for name in ("option_a", "option_b", "option_c", "option_d"):
                if len(values[name]) > 500:
                    errors.append(f"{name.replace('_', ' ').title()} must be 500 characters or fewer.")
            values["difficulty"] = values["difficulty"].lower()
            values["correct_option"] = values["correct_option"].upper()
            try:
                values["default_marks"] = int(values["default_marks"])
            except ValueError:
                errors.append("Marks must be a whole number from 1 to 100.")
            else:
                if not 1 <= values["default_marks"] <= 100:
                    errors.append("Marks must be a whole number from 1 to 100.")
            if values["difficulty"] not in BankQuestion.Difficulty.values:
                errors.append("Difficulty must be easy, medium, or hard.")
            if values["correct_option"] not in ("A", "B", "C", "D"):
                errors.append("Correct option must be A, B, C, or D.")

            candidate = None
            if not errors:
                candidate = BankQuestion(
                    subject=subject,
                    class_level=class_level,
                    topic=values["topic"],
                    difficulty=values["difficulty"],
                    question_text=values["question_text"],
                    option_a=values["option_a"],
                    option_b=values["option_b"],
                    option_c=values["option_c"],
                    option_d=values["option_d"],
                    correct_option=values["correct_option"],
                    default_marks=values["default_marks"],
                    created_by=created_by,
                )
                try:
                    candidate.full_clean(validate_unique=False, validate_constraints=False)
                except ValidationError as exc:
                    errors.extend(_error_messages(exc))

            records.append(
                {
                    "line": line_number,
                    "values": values,
                    "errors": errors,
                    "candidate": candidate if not errors else None,
                }
            )
        if row_count == 0:
            raise CSVImportError("The CSV has headers but no question rows.")

    except csv.Error as exc:
        raise CSVImportError(f"Malformed CSV: {exc}.") from exc

    seen_fingerprints = {}
    for record in records:
        candidate = record.get("candidate")
        if candidate is None:
            continue
        fingerprint = candidate.content_fingerprint
        if fingerprint in seen_fingerprints:
            first_line = seen_fingerprints[fingerprint]
            record["errors"].append(f"Duplicate question content; it first appears on row {first_line}.")
            record["candidate"] = None
        else:
            seen_fingerprints[fingerprint] = record["line"]

    fingerprints = [
        record["candidate"].content_fingerprint
        for record in records
        if record.get("candidate") is not None
    ]
    existing = set(
        BankQuestion.objects.filter(
            subject=subject,
            class_level=class_level,
            content_fingerprint__in=fingerprints,
        ).values_list("content_fingerprint", flat=True)
    )
    for record in records:
        candidate = record.get("candidate")
        if candidate and candidate.content_fingerprint in existing:
            record["errors"].append("A matching question already exists in this subject and class level.")
            record["candidate"] = None

    for record in records:
        record["valid"] = not record["errors"]
    return records


def stage_csv(contents, *, user_id, subject_id, class_level_id):
    """Store raw bytes privately and return a signed, user-bound confirmation token."""
    cleanup_staged_imports()
    directory = _prepare_staging_dir()
    batch_id = uuid.uuid4().hex
    path = directory / f"{batch_id}.csv"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "wb") as staged:
        staged.write(contents)
    token = signing.dumps(
        {
            "batch": batch_id,
            "user": user_id,
            "subject": subject_id,
            "class_level": class_level_id,
        },
        salt=STAGING_TOKEN_SALT,
    )
    return token


def load_staged_csv(token, *, user_id):
    try:
        payload = signing.loads(token, salt=STAGING_TOKEN_SALT, max_age=STAGING_MAX_AGE)
        batch_id = payload["batch"]
        if payload["user"] != user_id:
            raise CSVImportError("This preview belongs to a different account. Upload the file again.")
        if len(batch_id) != 32 or any(char not in "0123456789abcdef" for char in batch_id):
            raise CSVImportError("This preview is invalid. Upload the file again.")
    except signing.SignatureExpired as exc:
        raise CSVImportError("This preview expired. Upload the CSV file again.") from exc
    except (signing.BadSignature, KeyError, TypeError) as exc:
        raise CSVImportError("This preview is invalid. Upload the file again.") from exc
    directory = _staging_dir()
    try:
        directory_info = os.lstat(directory)
    except OSError as exc:
        raise CSVImportError("This preview is no longer available. Upload the file again.") from exc
    if not stat.S_ISDIR(directory_info.st_mode) or directory_info.st_uid != os.geteuid():
        raise CSVImportError("This preview is unavailable. Upload the file again.")
    path = directory / f"{batch_id}.csv"
    used_path = directory / f"{batch_id}.used"
    if used_path.exists():
        raise CSVImportError("This import has already been confirmed.")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError as exc:
        raise CSVImportError("This preview is no longer available. Upload the file again.") from exc
    except OSError as exc:
        raise CSVImportError("This preview is unavailable. Upload the file again.") from exc
    with os.fdopen(fd, "rb") as staged:
        info = os.fstat(staged.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise CSVImportError("This preview is unavailable. Upload the file again.")
        contents = staged.read(MAX_UPLOAD_BYTES + 1)
    if len(contents) > MAX_UPLOAD_BYTES:
        raise CSVImportError("The staged CSV exceeds the 1 MB limit. Upload the file again.")
    return payload, contents, path, used_path


def claim_staged_import(batch_id):
    """Acquire a filesystem claim so two confirmation requests cannot both save."""
    try:
        _prepare_staging_dir()
    except OSError as exc:
        raise CSVImportError("Secure import staging is unavailable. Upload the file again later.") from exc
    lock_path = _staging_dir() / f"{batch_id}.lock"
    try:
        fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise CSVImportError("This import is already being confirmed. Please wait and refresh.")
    os.close(fd)
    if (_staging_dir() / f"{batch_id}.used").exists():
        lock_path.unlink(missing_ok=True)
        raise CSVImportError("This import has already been confirmed.")
    return lock_path


def release_staged_import(lock_path, *, consumed=False, used_path=None, csv_path=None):
    if consumed:
        fd = os.open(used_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        csv_path.unlink(missing_ok=True)
    lock_path.unlink(missing_ok=True)


def cleanup_staged_imports():
    """Remove expired temporary batches and stale claims."""
    directory = _staging_dir()
    try:
        info = os.lstat(directory)
    except OSError:
        return
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        return
    cutoff = timezone.now().timestamp() - STAGING_MAX_AGE
    for path in directory.iterdir():
        try:
            if path.lstat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            continue
