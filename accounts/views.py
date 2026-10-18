from functools import wraps
import csv
import hashlib
import io
import logging
import uuid

from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth import get_user_model
from django.contrib.auth.views import PasswordChangeView, redirect_to_login
from django.core.exceptions import PermissionDenied, ValidationError
from django.core import signing
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.views.decorators.http import require_POST

from academics.models import AcademicTerm, ClassArm, StudentEnrollment
from academics.models import TeacherAssignment

from .bulk_registration import MAX_ROWS, parse_student_csv
from .forms import BulkStudentRegistrationForm
from .models import UserProfile

logger = logging.getLogger(__name__)
LOGIN_FAILURE_LIMIT = 10
LOGIN_FAILURE_WINDOW_SECONDS = 15 * 60


def _login_throttle_key(request, username):
    # Do not store usernames or IP addresses directly in shared cache keys.
    fingerprint = hashlib.sha256(
        f"{request.META.get('REMOTE_ADDR', '')}\0{username.strip().casefold()}".encode()
    ).hexdigest()
    return f"accounts:login-failures:{fingerprint}"


class AccountAuthenticationForm(AuthenticationForm):
    def clean(self):
        username = self.cleaned_data.get("username")
        if username and not get_user_model().objects.filter(username=username).exists():
            profile = UserProfile.objects.filter(
                registration_number=username.strip().upper()
            ).select_related("user").first()
            if profile:
                self.cleaned_data["username"] = profile.user.get_username()
        return super().clean()


def login_view(request):
    if request.user.is_authenticated:
        return redirect("accounts:dashboard")

    form = AccountAuthenticationForm(request=request, data=request.POST or None)
    throttle_key = _login_throttle_key(request, request.POST.get("username", ""))
    if request.method == "POST":
        try:
            failures = cache.get(throttle_key, 0)
        except Exception:
            logger.exception("Login throttle cache is unavailable")
            return render(request, "errors/503.html", status=503)
        if failures >= LOGIN_FAILURE_LIMIT:
            response = render(request, "errors/429.html", status=429)
            response["Retry-After"] = str(LOGIN_FAILURE_WINDOW_SECONDS)
            return response
    if request.method == "POST" and form.is_valid():
        try:
            cache.delete(throttle_key)
        except Exception:
            logger.exception("Could not clear login throttle counter")
        login(request, form.get_user())
        return redirect("accounts:dashboard")

    if request.method == "POST" and form.errors:
        try:
            if not cache.add(throttle_key, 1, timeout=LOGIN_FAILURE_WINDOW_SECONDS):
                try:
                    cache.incr(throttle_key)
                except ValueError:
                    cache.add(throttle_key, 1, timeout=LOGIN_FAILURE_WINDOW_SECONDS)
        except Exception:
            logger.exception("Login throttle cache is unavailable")
            return render(request, "errors/503.html", status=503)

    return render(request, "accounts/login.html", {"form": form})


@require_POST
@login_required(login_url="accounts:login")
def logout_view(request):
    logout(request)
    return redirect("home")


def role_required(required_role):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path(), "accounts:login")

            if request.user.is_superuser:
                if required_role != UserProfile.Role.ADMINISTRATOR:
                    raise PermissionDenied
            else:
                profile = getattr(request.user, "profile", None)
                if profile is None or profile.role != required_role:
                    raise PermissionDenied

            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator


@login_required(login_url="accounts:login")
def dashboard(request):
    if request.user.is_superuser:
        role = UserProfile.Role.ADMINISTRATOR
    else:
        profile = getattr(request.user, "profile", None)
        if profile is None:
            raise PermissionDenied
        role = profile.role

    destinations = {
        UserProfile.Role.STUDENT: "accounts:student_dashboard",
        UserProfile.Role.TEACHER: "accounts:teacher_dashboard",
        UserProfile.Role.ADMINISTRATOR: "accounts:administrator_dashboard",
    }
    try:
        return redirect(destinations[role])
    except KeyError as exc:
        raise PermissionDenied from exc


def _render_role_dashboard(request, role):
    return render(request, "accounts/dashboard.html", {"role": role})


@role_required(UserProfile.Role.STUDENT)
def student_dashboard(request):
    from exams.services import student_dashboard_data

    return render(
        request,
        "exams/student_dashboard.html",
        {"student": request.user.profile, **student_dashboard_data(request.user.profile)},
    )


@role_required(UserProfile.Role.TEACHER)
def teacher_dashboard(request):
    from exams.models import Exam

    assignments = TeacherAssignment.objects.filter(
        teacher=request.user.profile
    ).select_related("subject", "class_arm__level", "term__session")
    exams = Exam.objects.filter(assignment__teacher=request.user.profile).select_related(
        "assignment__subject", "assignment__class_arm__level", "assignment__term__session"
    )
    exam_status = {status: exams.filter(status=status).count() for status, _ in Exam.Status.choices}
    return render(
        request,
        "accounts/dashboard.html",
        {
            "role": UserProfile.Role.TEACHER,
            "assignments": assignments,
            "teacher_exams": exams,
            "assignment_count": assignments.count(),
            "class_count": assignments.values("class_arm_id").distinct().count(),
            "subject_count": assignments.values("subject_id").distinct().count(),
            "exam_status": exam_status,
        },
    )


@role_required(UserProfile.Role.ADMINISTRATOR)
def administrator_dashboard(request):
    from academics.models import AcademicSession, ClassArm, Subject, StudentEnrollment
    from exams.models import Exam
    from results.models import Result

    counts = {
        "students": UserProfile.objects.filter(role=UserProfile.Role.STUDENT).count(),
        "teachers": UserProfile.objects.filter(role=UserProfile.Role.TEACHER).count(),
        "classes": ClassArm.objects.count(),
        "subjects": Subject.objects.filter(is_active=True).count(),
        "enrollments": StudentEnrollment.objects.filter(status=StudentEnrollment.Status.ACTIVE).count(),
        "exams": Exam.objects.count(),
        "results": Result.objects.count(),
        "sessions": AcademicSession.objects.count(),
    }
    return render(
        request,
        "accounts/dashboard.html",
        {"role": UserProfile.Role.ADMINISTRATOR, "counts": counts},
    )


class AccountPasswordChangeView(PasswordChangeView):
    template_name = "accounts/password_change.html"
    success_url = reverse_lazy("accounts:password_change_done")

    def dispatch(self, request, *args, **kwargs):
        profile = getattr(request.user, "profile", None)
        if profile and profile.role == UserProfile.Role.STUDENT:
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


@login_required(login_url="accounts:login")
def password_change_done(request):
    return render(request, "accounts/password_change_done.html")


@login_required(login_url="accounts:login")
@role_required(UserProfile.Role.ADMINISTRATOR)
def bulk_student_registration(request):
    if request.method == "POST" and request.POST.get("action") == "import":
        return _commit_bulk_student_registration(request)

    form = BulkStudentRegistrationForm(request.POST or None, request.FILES or None)
    if request.method != "POST":
        return render(request, "accounts/bulk_student_registration.html", {"form": form})
    if not form.is_valid():
        return render(request, "accounts/bulk_student_registration.html", {"form": form})

    class_arm = form.cleaned_data["class_arm"]
    term = form.cleaned_data["term"]
    try:
        rows = parse_student_csv(
            form.cleaned_data["csv_file"], class_arm=class_arm, term=term
        )
    except ValidationError as exc:
        form.add_error("csv_file", exc)
        return render(request, "accounts/bulk_student_registration.html", {"form": form})

    token = signing.dumps(
        {
            "class_arm_id": class_arm.pk,
            "term_id": term.pk,
            "rows": rows,
        },
        salt="accounts.bulk_student_registration",
    )
    return render(
        request,
        "accounts/bulk_student_registration.html",
        {
            "form": form,
            "rows": rows,
            "preview_token": token,
            "preview_mode": True,
            "max_rows": MAX_ROWS,
        },
    )


def _commit_bulk_student_registration(request):
    try:
        payload = signing.loads(
            request.POST.get("preview_token", ""),
            salt="accounts.bulk_student_registration",
            max_age=1800,
        )
        class_arm = get_object_or_404(ClassArm, pk=payload["class_arm_id"])
        term = get_object_or_404(AcademicTerm, pk=payload["term_id"])
        rows = payload["rows"]
        if not isinstance(rows, list) or len(rows) > MAX_ROWS:
            raise signing.BadSignature("Invalid preview data")
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError):
        form = BulkStudentRegistrationForm()
        form.add_error(None, "This preview expired or is invalid. Please upload the CSV again.")
        return render(request, "accounts/bulk_student_registration.html", {"form": form})

    User = get_user_model()
    counts = {"created_accounts": 0, "created_enrollments": 0, "skipped_duplicates": 0, "failed_rows": 0}
    report_rows = []
    for row in rows:
        if row.get("errors"):
            if row.get("duplicate"):
                counts["skipped_duplicates"] += 1
            else:
                counts["failed_rows"] += 1
                report_rows.append(_report_row(row, "; ".join(row["errors"])))
            continue

        registration_number = row["registration_number"]
        if (
            User.objects.filter(username__iexact=registration_number).exists()
            or UserProfile.objects.filter(registration_number__iexact=registration_number).exists()
        ):
            counts["skipped_duplicates"] += 1
            continue

        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    username=registration_number,
                    password=row["surname"].lower(),
                    first_name=row["first_name"],
                    last_name=row["surname"],
                )
                profile = user.profile
                profile.role = UserProfile.Role.STUDENT
                profile.registration_number = registration_number
                profile.surname_password_login = True
                profile.save()
                StudentEnrollment.objects.create(
                    student=profile,
                    class_arm=class_arm,
                    term=term,
                    status=StudentEnrollment.Status.ACTIVE,
                )
        except IntegrityError:
            # A concurrent or pre-existing record wins; the transaction rolls back
            # the newly created user/profile rather than leaving a partial account.
            counts["skipped_duplicates"] += 1
        except ValidationError as exc:
            counts["failed_rows"] += 1
            report_rows.append(_report_row(row, "; ".join(exc.messages)))
        else:
            counts["created_accounts"] += 1
            counts["created_enrollments"] += 1

    report_id = None
    if report_rows:
        report_id = uuid.uuid4()
        request.session[f"bulk_student_import_report_{report_id}"] = report_rows
    return render(
        request,
        "accounts/bulk_student_registration.html",
        {"result": counts, "report_id": report_id, "selected_class_arm": class_arm, "selected_term": term},
    )


def _report_row(row, reason):
    return {
        "line": row.get("line", ""),
        "registration_number": row.get("registration_number", ""),
        "reason": reason,
    }


@login_required(login_url="accounts:login")
@role_required(UserProfile.Role.ADMINISTRATOR)
def bulk_student_registration_template(request):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("first_name", "surname", "registration_number"))
    writer.writerow(("Amina", "Bello", "TLS-2026-001"))
    response = HttpResponse(output.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="student-registration-template.csv"'
    return response


@login_required(login_url="accounts:login")
@role_required(UserProfile.Role.ADMINISTRATOR)
def bulk_student_registration_error_report(request, report_id):
    report = request.session.get(f"bulk_student_import_report_{report_id}")
    if report is None:
        raise PermissionDenied
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("row", "registration_number", "error"))
    writer.writerows((row["line"], row["registration_number"], row["reason"]) for row in report)
    response = HttpResponse(output.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="student-registration-errors.csv"'
    return response
