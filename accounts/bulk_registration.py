import csv
import io

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from academics.models import StudentEnrollment
from .models import UserProfile

MAX_CSV_BYTES = 1_000_000
MAX_ROWS = 500
EXPECTED_HEADERS = {"first_name", "surname", "registration_number"}


def normalize_name(value):
    return " ".join(value.split()).title()


def parse_student_csv(uploaded_file, *, class_arm, term):
    """Parse and validate every non-empty CSV row without writing records."""
    if uploaded_file.size > MAX_CSV_BYTES:
        raise ValidationError("The CSV file must be 1 MB or smaller.")
    try:
        contents = uploaded_file.read().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError("The file must use UTF-8 text encoding.") from exc

    reader = csv.DictReader(io.StringIO(contents, newline=""))
    if not reader.fieldnames:
        raise ValidationError("The CSV file must include a header row.")
    headers = ["_".join(header.strip().lower().split()) for header in reader.fieldnames]
    if len(headers) != len(set(headers)) or set(headers) != EXPECTED_HEADERS:
        raise ValidationError(
            "Use exactly these column headings: first_name, surname, registration_number."
        )
    reader.fieldnames = headers

    rows = []
    rows_seen = 0
    seen_registrations = set()
    User = get_user_model()
    username_field = User._meta.get_field(User.USERNAME_FIELD)

    try:
        for line_number, raw in enumerate(reader, start=2):
            if not any(value for value in raw.values() if value):
                continue
            rows_seen += 1
            if rows_seen > MAX_ROWS:
                raise ValidationError(f"A file may contain no more than {MAX_ROWS} student rows.")
            if None in raw:
                rows.append(
                    _error_row(line_number, "This row has more values than the header.")
                )
                continue
            values = {key: (value or "").strip() for key, value in raw.items()}
            if not any(values.values()):
                continue
            first_name = normalize_name(values["first_name"])
            surname = normalize_name(values["surname"])
            registration_number = values["registration_number"].strip().upper()
            row = {
                "line": line_number,
                "first_name": first_name,
                "surname": surname,
                "registration_number": registration_number,
                "errors": [],
                "duplicate": False,
            }

            if not first_name:
                row["errors"].append("First name is required.")
            elif len(first_name) > User._meta.get_field("first_name").max_length:
                row["errors"].append("First name is too long.")
            if not surname:
                row["errors"].append("Surname is required.")
            elif len(surname) > User._meta.get_field("last_name").max_length:
                row["errors"].append("Surname is too long.")
            if not registration_number:
                row["errors"].append("Registration number is required.")
            elif len(registration_number) > 32:
                row["errors"].append("Registration number must be 32 characters or fewer.")
            else:
                try:
                    username_field.clean(registration_number, None)
                except ValidationError:
                    row["errors"].append(
                        "Registration number must be valid as a username (no spaces or unsupported characters)."
                    )

            if registration_number and not row["errors"]:
                if registration_number in seen_registrations:
                    row["duplicate"] = True
                    row["errors"].append("This registration number appears earlier in the file.")
                else:
                    seen_registrations.add(registration_number)
                    if User.objects.filter(username__iexact=registration_number).exists():
                        row["duplicate"] = True
                        row["errors"].append("A username with this registration number already exists.")
                    elif UserProfile.objects.filter(
                        registration_number__iexact=registration_number
                    ).exists():
                        row["duplicate"] = True
                        row["errors"].append("This registration number is already in use.")

            if not row["errors"] and StudentEnrollment.objects.filter(
                student__registration_number__iexact=registration_number, term=term
            ).exists():
                row["duplicate"] = True
                row["errors"].append("This student is already enrolled for the selected term.")
            rows.append(row)
    except csv.Error as exc:
        raise ValidationError(f"The CSV file could not be read: {exc}") from exc

    if not rows:
        raise ValidationError("The CSV file contains no student rows.")

    # Keep the selections in the signed preview so the commit matches the review.
    return rows


def _error_row(line, message):
    return {
        "line": line,
        "first_name": "",
        "surname": "",
        "registration_number": "",
        "errors": [message],
        "duplicate": False,
    }
