import math
import random
import uuid
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import F, Q
from django.db.models.deletion import ProtectedError
from django.forms import inlineformset_factory
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST, require_http_methods

from accounts.models import UserProfile
from results.services import grade_attempt

from academics.models import ClassLevel, Subject, TeacherAssignment
from .csv_import import (
    CSVImportError,
    MAX_IMPORT_ROWS,
    MAX_UPLOAD_BYTES,
    claim_staged_import,
    cleanup_staged_imports,
    load_staged_csv,
    parse_question_csv,
    release_staged_import,
    stage_csv,
    template_csv_bytes,
)
from .forms import (
    BankQuestionCSVImportForm,
    BankQuestionForm,
    ExamManagementForm,
    ExamQuestionInlineForm,
    ExamQuestionInlineFormSet,
)
from .models import BankQuestion, Exam, ExamAttempt, Question, StudentAnswer
from .services import (
    can_start_exam,
    eligible_exams_for,
    has_active_enrollment,
    student_dashboard_data,
)


def _wants_json(request):
    return "application/json" in request.headers.get("Accept", "").lower()


def _student_profile(request):
    if not request.user.is_active:
        raise PermissionDenied
    profile = getattr(request.user, "profile", None)
    if profile is None or profile.role != UserProfile.Role.STUDENT:
        raise PermissionDenied
    return profile


def _question_bank_profile(request):
    if not request.user.is_active:
        raise PermissionDenied
    profile = getattr(request.user, "profile", None)
    if profile is None or profile.role not in (
        UserProfile.Role.TEACHER,
        UserProfile.Role.ADMINISTRATOR,
    ):
        raise PermissionDenied
    return profile


def _teacher_profile(request):
    if not request.user.is_active:
        raise PermissionDenied
    profile = getattr(request.user, "profile", None)
    if profile is None or profile.role != UserProfile.Role.TEACHER:
        raise PermissionDenied
    return profile


def _exam_question_formset(*args, **kwargs):
    formset_class = inlineformset_factory(
        Exam,
        Question,
        form=ExamQuestionInlineForm,
        formset=ExamQuestionInlineFormSet,
        extra=2,
        can_delete=True,
    )
    return formset_class(*args, **kwargs)


@login_required(login_url="accounts:login")
def teacher_exams(request):
    profile = _teacher_profile(request)
    exams = Exam.objects.filter(assignment__teacher=profile).select_related(
        "assignment__subject", "assignment__class_arm__level", "assignment__term__session"
    )
    return render(request, "exams/teacher_exams.html", {"exams": exams})


@login_required(login_url="accounts:login")
@require_http_methods(["GET", "POST"])
def teacher_exam_create(request):
    return _teacher_exam_form(request)


@login_required(login_url="accounts:login")
@require_http_methods(["GET", "POST"])
def teacher_exam_edit(request, exam_id):
    profile = _teacher_profile(request)
    exam = get_object_or_404(
        Exam.objects.filter(assignment__teacher=profile, status=Exam.Status.DRAFT),
        pk=exam_id,
    )
    return _teacher_exam_form(request, exam=exam)


def _teacher_exam_form(request, exam=None):
    profile = _teacher_profile(request)
    if exam is not None and (
        exam.status != Exam.Status.DRAFT or not exam.can_be_managed_by(request.user)
    ):
        raise PermissionDenied
    form = ExamManagementForm(request.POST or None, instance=exam, profile=profile)
    formset = _exam_question_formset(
        request.POST or None,
        request.FILES or None,
        instance=exam or Exam(),
        prefix="questions",
        form_kwargs={"request": request},
    )
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        status = form.cleaned_data["status"]
        exam = form.save(commit=False)
        exam.created_by = profile if exam.pk is None else exam.created_by
        exam.status = Exam.Status.DRAFT
        try:
            with transaction.atomic():
                exam.save()
                formset.instance = exam
                formset.save()
                if status == Exam.Status.PUBLISHED:
                    exam.publish()
        except (DatabaseError, IntegrityError, ValidationError) as exc:
            if isinstance(exc, ValidationError):
                message = "; ".join(exc.messages)
            else:
                message = "The exam could not be saved. Check the question order and try again."
            form.add_error(None, message)
            if exam._state.adding is False:
                # A rolled-back new object has a primary key in memory but no row.
                if not Exam.objects.filter(pk=exam.pk).exists():
                    exam.pk = None
            form.instance = exam
            formset.instance = exam
        else:
            if status == Exam.Status.PUBLISHED:
                messages.success(request, "Exam saved and published.")
            else:
                messages.success(request, "Exam draft saved.")
            return redirect("exams:teacher_exams")
    return render(
        request,
        "exams/teacher_exam_form.html",
        {"form": form, "formset": formset, "exam": exam},
    )


def _manageable_bank_questions(profile):
    questions = BankQuestion.objects.select_related(
        "subject", "class_level", "created_by__user"
    )
    if profile.role == UserProfile.Role.ADMINISTRATOR:
        return questions
    pairs = TeacherAssignment.objects.filter(teacher=profile).values_list(
        "subject_id", "class_arm__level_id"
    ).distinct()
    allowed = Q()
    found = False
    for subject_id, level_id in pairs:
        allowed |= Q(subject_id=subject_id, class_level_id=level_id)
        found = True
    return questions.filter(allowed).distinct() if found else questions.none()


@login_required(login_url="accounts:login")
def question_bank(request):
    profile = _question_bank_profile(request)
    questions = _manageable_bank_questions(profile)
    return render(request, "exams/question_bank.html", {"questions": questions})


@login_required(login_url="accounts:login")
@require_http_methods(["GET", "POST"])
def question_bank_create(request):
    profile = _question_bank_profile(request)
    form = BankQuestionForm(
        request.POST or None, request.FILES or None, profile=profile
    )
    if request.method == "POST" and form.is_valid():
        question = form.save(commit=False)
        question.created_by = profile
        try:
            with transaction.atomic():
                question.save()
        except (IntegrityError, ValidationError):
            form.add_error(
                None,
                "A matching question already exists in this subject and class level.",
            )
        else:
            messages.success(request, "Question added to the question bank.")
            return redirect("exams:question_bank")
    return render(
        request,
        "exams/question_bank_form.html",
        {"form": form, "page_title": "Add a bank question"},
    )


@login_required(login_url="accounts:login")
@require_http_methods(["GET", "POST"])
def question_bank_edit(request, question_id):
    profile = _question_bank_profile(request)
    question = get_object_or_404(_manageable_bank_questions(profile), pk=question_id)
    form = BankQuestionForm(
        request.POST or None,
        request.FILES or None,
        instance=question,
        profile=profile,
    )
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                form.save()
        except (IntegrityError, ValidationError):
            form.add_error(
                None,
                "A matching question already exists in this subject and class level.",
            )
        else:
            messages.success(request, "Question bank entry updated.")
            return redirect("exams:question_bank")
    return render(
        request,
        "exams/question_bank_form.html",
        {"form": form, "page_title": "Edit a bank question", "question": question},
    )


@login_required(login_url="accounts:login")
@require_http_methods(["GET", "POST"])
def question_bank_delete(request, question_id):
    profile = _question_bank_profile(request)
    question = get_object_or_404(_manageable_bank_questions(profile), pk=question_id)
    if request.method == "POST":
        try:
            question.delete()
        except ProtectedError:
            messages.error(
                request,
                "This question is used by an exam and cannot be deleted. You can still edit it.",
            )
        else:
            messages.success(request, "Question removed from the question bank.")
        return redirect("exams:question_bank")
    return render(
        request,
        "exams/question_bank_confirm_delete.html",
        {"question": question, "in_use": question.exam_questions.exists()},
    )


@login_required(login_url="accounts:login")
def question_bank_import_template(request):
    _question_bank_profile(request)
    response = HttpResponse(template_csv_bytes(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="question-bank-template.csv"'
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required(login_url="accounts:login")
@require_http_methods(["GET", "POST"])
def question_bank_import(request):
    profile = _question_bank_profile(request)
    context = {
        "form": BankQuestionCSVImportForm(profile=profile),
        "max_import_rows": MAX_IMPORT_ROWS,
        "max_upload_bytes": MAX_UPLOAD_BYTES,
    }
    if request.method == "GET":
        cleanup_staged_imports()
        return render(request, "exams/question_bank_import.html", context)
    if request.POST.get("action") == "confirm":
        return _confirm_question_bank_import(request, profile, context)

    form = BankQuestionCSVImportForm(request.POST, request.FILES, profile=profile)
    context["form"] = form
    if not form.is_valid():
        return render(request, "exams/question_bank_import.html", context)
    csv_file = form.cleaned_data["csv_file"]
    contents = csv_file.read(MAX_UPLOAD_BYTES + 1)
    try:
        records = parse_question_csv(
            contents,
            subject=form.cleaned_data["subject"],
            class_level=form.cleaned_data["class_level"],
            created_by=profile,
        )
    except CSVImportError as exc:
        context["preview_error"] = str(exc)
        return render(request, "exams/question_bank_import.html", context)

    valid = all(record["valid"] for record in records)
    token = None
    if valid:
        try:
            token = stage_csv(
                contents,
                user_id=profile.pk,
                subject_id=form.cleaned_data["subject"].pk,
                class_level_id=form.cleaned_data["class_level"].pk,
            )
        except OSError:
            context["preview_error"] = (
                "The server could not securely hold this preview. Please try again later."
            )
            return render(request, "exams/question_bank_import.html", context)
    return _render_question_import_preview(
        request,
        context,
        records,
        token=token,
        scope_subject=form.cleaned_data["subject"],
        scope_class_level=form.cleaned_data["class_level"],
    )


def _render_question_import_preview(
    request,
    context,
    records,
    *,
    token=None,
    scope_subject=None,
    scope_class_level=None,
    confirmation_error=None,
):
    context.update(
        {
            "records": records,
            "valid_count": sum(record["valid"] for record in records),
            "invalid_count": sum(not record["valid"] for record in records),
            "batch_token": token,
            "scope_subject": scope_subject,
            "scope_class_level": scope_class_level,
            "confirmation_error": confirmation_error,
        }
    )
    return render(request, "exams/question_bank_import_preview.html", context)


def _confirm_question_bank_import(request, profile, context):
    if request.POST.get("confirm_import") != "yes":
        return _render_question_import_preview(
            request,
            context,
            [],
            confirmation_error="Tick the confirmation box before importing the batch.",
        )
    try:
        payload, contents, csv_path, used_path = load_staged_csv(
            request.POST.get("batch_token", ""), user_id=profile.pk
        )
        subject = Subject.objects.get(pk=payload["subject"])
        class_level = ClassLevel.objects.get(pk=payload["class_level"])
    except (CSVImportError, Subject.DoesNotExist, ClassLevel.DoesNotExist) as exc:
        return _render_question_import_preview(
            request,
            context,
            [],
            confirmation_error=str(exc),
        )

    if profile.role == UserProfile.Role.TEACHER and not TeacherAssignment.objects.filter(
        teacher=profile, subject=subject, class_arm__level=class_level
    ).exists():
        return _render_question_import_preview(
            request,
            context,
            [],
            confirmation_error="Your assignment changed. You are no longer authorized for this scope.",
        )

    try:
        lock_path = claim_staged_import(payload["batch"])
    except CSVImportError as exc:
        return _render_question_import_preview(
            request,
            context,
            [],
            confirmation_error=str(exc),
        )

    records = []
    try:
        # Re-parse the original server-side file and recheck duplicates within
        # the current database state immediately before writing.
        records = parse_question_csv(
            contents,
            subject=subject,
            class_level=class_level,
            created_by=profile,
        )
        if not all(record["valid"] for record in records):
            release_staged_import(lock_path)
            return _render_question_import_preview(
                request,
                context,
                records,
                confirmation_error=(
                    "The questions changed since preview or now conflict with the bank. "
                    "No questions were imported. Review the errors and upload the file again."
                ),
            )
        with transaction.atomic():
            for record in records:
                record["candidate"].save()
    except (DatabaseError, ValidationError, CSVImportError) as exc:
        release_staged_import(lock_path)
        if isinstance(exc, CSVImportError):
            message = str(exc)
        else:
            message = (
                "The batch could not be saved because validation or a duplicate check failed. "
                "No questions were imported."
            )
        return _render_question_import_preview(
            request,
            context,
            records,
            confirmation_error=message,
        )
    except Exception:
        # Keep unexpected database/storage failures all-or-nothing and leave the
        # staged file available for a fresh preview attempt.
        release_staged_import(lock_path)
        raise

    try:
        release_staged_import(
            lock_path,
            consumed=True,
            used_path=used_path,
            csv_path=csv_path,
        )
    except OSError:
        # The database's unique content constraint still prevents a replay
        # from creating duplicates if cleanup cannot write the marker.
        lock_path.unlink(missing_ok=True)
    messages.success(request, f"Imported {len(records)} question(s) into the question bank.")
    return redirect("exams:question_bank")


def _owned_attempt(request, profile, attempt_id, lock=False):
    queryset = ExamAttempt.objects.select_related("exam", "exam__assignment__subject")
    if lock:
        queryset = queryset.select_for_update()
    record = get_object_or_404(queryset, pk=attempt_id, student=profile)
    if not has_active_enrollment(profile, record.exam):
        raise PermissionDenied
    return record


def _finish_expired(attempt, now=None):
    now = now or timezone.now()
    if attempt.status != ExamAttempt.Status.IN_PROGRESS or now < attempt.deadline_at:
        return False
    with transaction.atomic():
        locked = ExamAttempt.objects.select_for_update().get(pk=attempt.pk)
        if locked.status == ExamAttempt.Status.IN_PROGRESS and now >= locked.deadline_at:
            locked.finalize(ExamAttempt.Status.EXPIRED, at=now)
            grade_attempt(locked.pk)
            attempt.refresh_from_db()
            return True
    return False


def _finish_if_exam_closed(attempt, now=None):
    now = now or timezone.now()
    if attempt.status != ExamAttempt.Status.IN_PROGRESS or attempt.exam.status == Exam.Status.PUBLISHED:
        return False
    with transaction.atomic():
        locked = ExamAttempt.objects.select_for_update().select_related("exam").get(pk=attempt.pk)
        if (
            locked.status == ExamAttempt.Status.IN_PROGRESS
            and locked.exam.status != Exam.Status.PUBLISHED
        ):
            locked.finalize(ExamAttempt.Status.REVOKED, at=now)
            grade_attempt(locked.pk)
            attempt.refresh_from_db()
            return True
    return False


@login_required(login_url="accounts:login")
def student_dashboard(request):
    profile = _student_profile(request)
    return render(
        request,
        "exams/student_dashboard.html",
        {"student": profile, **student_dashboard_data(profile)},
    )


@login_required(login_url="accounts:login")
def exam_instructions(request, exam_id):
    profile = _student_profile(request)
    exam = get_object_or_404(
        Exam.objects.select_related(
            "assignment__class_arm__level", "assignment__subject", "assignment__term__session"
        ),
        pk=exam_id,
        status=Exam.Status.PUBLISHED,
        closes_at__gt=timezone.now(),
    )
    if not has_active_enrollment(profile, exam):
        raise PermissionDenied
    attempt = ExamAttempt.objects.filter(exam=exam, student=profile).first()
    if attempt:
        _finish_expired(attempt)
        attempt.refresh_from_db()
    return render(
        request,
        "exams/instructions.html",
        {"exam": exam, "attempt": attempt, "can_start": can_start_exam(profile, exam)},
    )


@login_required(login_url="accounts:login")
@require_POST
def start_attempt(request, exam_id):
    profile = _student_profile(request)
    exam = get_object_or_404(Exam, pk=exam_id)
    existing = ExamAttempt.objects.filter(exam=exam, student=profile).first()
    now = timezone.now()
    if existing:
        _finish_if_exam_closed(existing, now)
        _finish_expired(existing, now)
        existing.refresh_from_db()
        if existing.status == ExamAttempt.Status.IN_PROGRESS:
            return redirect("exams:attempt", attempt_id=existing.pk)
        return redirect("exams:attempt_complete", attempt_id=existing.pk)
    if not can_start_exam(profile, exam, now):
        raise PermissionDenied

    deadline = min(now + timedelta(minutes=exam.duration_minutes), exam.closes_at)
    question_order = list(
        exam.questions.order_by("order").values_list("pk", flat=True)
    )
    random.shuffle(question_order)
    try:
        attempt, _created = ExamAttempt.objects.get_or_create(
            exam=exam,
            student=profile,
            defaults={
                "started_at": now,
                "deadline_at": deadline,
                "question_order": question_order,
            },
        )
    except IntegrityError:
        # The database uniqueness constraint resolves simultaneous start requests.
        attempt = get_object_or_404(ExamAttempt, exam=exam, student=profile)
    if attempt.status == ExamAttempt.Status.IN_PROGRESS and now < attempt.deadline_at:
        return redirect("exams:attempt", attempt_id=attempt.pk)
    _finish_expired(attempt, now)
    return redirect("exams:attempt_complete", attempt_id=attempt.pk)


@login_required(login_url="accounts:login")
def attempt(request, attempt_id):
    profile = _student_profile(request)
    record = _owned_attempt(request, profile, attempt_id)
    now = timezone.now()
    if _finish_if_exam_closed(record, now) or _finish_expired(record, now):
        record.refresh_from_db()
    if record.status != ExamAttempt.Status.IN_PROGRESS:
        return render(request, "exams/attempt_complete.html", {"attempt": record})
    answers = {
        answer.question_id: answer
        for answer in StudentAnswer.objects.filter(attempt=record).exclude(
            selected_option__isnull=True
        )
    }
    review_ids = set(
        StudentAnswer.objects.filter(attempt=record, is_marked_for_review=True)
        .values_list("question_id", flat=True)
    )
    remaining_seconds = max(0, math.ceil((record.deadline_at - now).total_seconds()))
    questions = record.exam.questions.only(
        "id", "exam_id", "order", "question_text", "option_a", "option_b", "option_c", "option_d"
    )
    questions_by_id = {question.pk: question for question in questions}
    ordered_ids = record.question_order or list(questions_by_id)
    ordered_questions = [
        questions_by_id[question_id]
        for question_id in ordered_ids
        if question_id in questions_by_id
    ]
    included_ids = set(ordered_ids)
    ordered_questions.extend(
        question
        for question in questions_by_id.values()
        if question.pk not in included_ids
    )
    question_rows = [
        {
            "question": question,
            "selected": answers[question.pk].selected_option if question.pk in answers else None,
            "answer_version": answers[question.pk].answer_version if question.pk in answers else 0,
            "marked_for_review": question.pk in review_ids,
            "options": (
                ("A", question.option_a),
                ("B", question.option_b),
                ("C", question.option_c),
                ("D", question.option_d),
            ),
        }
        for question in ordered_questions
    ]
    return render(
        request,
        "exams/attempt.html",
        {
            "attempt": record,
            "question_rows": question_rows,
            "answered_count": len(answers),
            "review_ids": review_ids,
            "remaining_seconds": remaining_seconds,
        },
    )


@require_POST
def save_answer(request, attempt_id, question_id):
    wants_json = _wants_json(request)
    if not request.user.is_authenticated:
        if wants_json:
            return JsonResponse({"error": "authentication_required"}, status=401)
        return redirect_to_login(request.get_full_path(), reverse("accounts:login"))
    profile = _student_profile(request)
    try:
        expected_version = int(request.POST.get("answer_version", "0"))
        raw_token = request.POST.get("save_token", "")
        token = str(uuid.UUID(raw_token)) if raw_token else str(uuid.uuid4())
    except (TypeError, ValueError, AttributeError):
        if wants_json:
            return JsonResponse({"error": "invalid_save_request"}, status=400)
        return HttpResponse("Invalid save request.", status=400)
    if expected_version < 0:
        if wants_json:
            return JsonResponse({"error": "invalid_save_request"}, status=400)
        return HttpResponse("Invalid save request.", status=400)
    with transaction.atomic():
        record = _owned_attempt(request, profile, attempt_id, lock=True)
        now = timezone.now()
        if record.status != ExamAttempt.Status.IN_PROGRESS:
            if wants_json:
                return JsonResponse({"error": "attempt_finalized"}, status=409)
            return HttpResponse("This attempt is already finalized.", status=409)
        if record.exam.status != Exam.Status.PUBLISHED:
            record.finalize(ExamAttempt.Status.REVOKED, at=now)
            grade_attempt(record.pk)
            if wants_json:
                return JsonResponse({"error": "attempt_closed"}, status=410)
            return render(request, "exams/attempt_complete.html", {"attempt": record}, status=410)
        if now >= record.deadline_at:
            record.finalize(ExamAttempt.Status.EXPIRED, at=now)
            grade_attempt(record.pk)
            if wants_json:
                return JsonResponse({"error": "attempt_expired"}, status=410)
            return render(request, "exams/attempt_complete.html", {"attempt": record}, status=410)
        question = get_object_or_404(Question, pk=question_id, exam_id=record.exam_id)
        choice = request.POST.get("selected_option", "")
        if choice not in Question.Option.values:
            if wants_json:
                return JsonResponse({"error": "invalid_answer"}, status=400)
            return HttpResponse("Choose one of the listed answer options.", status=400)
        answer = StudentAnswer.objects.filter(attempt=record, question=question).first()
        if answer and answer.last_save_token == token:
            if answer.selected_option != choice:
                if wants_json:
                    return JsonResponse({"error": "save_token_conflict"}, status=409)
                return HttpResponse("This save request conflicts with a newer answer.", status=409)
            receipt_version = answer.answer_version
        elif answer and answer.answer_version != expected_version:
            if wants_json:
                return JsonResponse(
                    {"error": "answer_version_conflict", "current_version": answer.answer_version},
                    status=409,
                )
            return HttpResponse("This answer changed in another request. Reload the attempt.", status=409)
        elif answer is None:
            try:
                with transaction.atomic():
                    answer = StudentAnswer.objects.create(
                        attempt=record, question=question, selected_option=choice,
                        answer_version=1, last_save_token=token,
                    )
                receipt_version = answer.answer_version
            except IntegrityError:
                answer = StudentAnswer.objects.get(attempt=record, question=question)
                if wants_json:
                    return JsonResponse(
                        {"error": "answer_version_conflict", "current_version": answer.answer_version},
                        status=409,
                    )
                return HttpResponse("This answer changed in another request. Reload the attempt.", status=409)
        else:
            changed = StudentAnswer.objects.filter(
                pk=answer.pk, answer_version=expected_version
            ).update(
                selected_option=choice,
                answer_version=F("answer_version") + 1,
                last_save_token=token,
                saved_at=now,
            )
            if not changed:
                answer.refresh_from_db()
                if wants_json:
                    return JsonResponse(
                        {"error": "answer_version_conflict", "current_version": answer.answer_version},
                        status=409,
                    )
                return HttpResponse("This answer changed in another request. Reload the attempt.", status=409)
            receipt_version = expected_version + 1
    if wants_json:
        return JsonResponse(
            {
                "saved": True,
                "question_id": question.pk,
                "selected_option": choice,
                "answer_version": receipt_version,
                "save_token": token,
            }
        )
    return redirect("exams:attempt", attempt_id=record.pk)


@require_POST
def mark_question_for_review(request, attempt_id, question_id):
    wants_json = _wants_json(request)
    if not request.user.is_authenticated:
        if wants_json:
            return JsonResponse({"error": "authentication_required"}, status=401)
        return redirect_to_login(request.get_full_path(), reverse("accounts:login"))
    profile = _student_profile(request)
    with transaction.atomic():
        record = _owned_attempt(request, profile, attempt_id, lock=True)
        now = timezone.now()
        if record.status != ExamAttempt.Status.IN_PROGRESS:
            if wants_json:
                return JsonResponse({"error": "attempt_finalized"}, status=409)
            return HttpResponse("This attempt is already finalized.", status=409)
        if record.exam.status != Exam.Status.PUBLISHED:
            record.finalize(ExamAttempt.Status.REVOKED, at=now)
            grade_attempt(record.pk)
            if wants_json:
                return JsonResponse({"error": "attempt_closed"}, status=410)
            return render(request, "exams/attempt_complete.html", {"attempt": record}, status=410)
        if now >= record.deadline_at:
            record.finalize(ExamAttempt.Status.EXPIRED, at=now)
            grade_attempt(record.pk)
            if wants_json:
                return JsonResponse({"error": "attempt_expired"}, status=410)
            return render(request, "exams/attempt_complete.html", {"attempt": record}, status=410)
        question = get_object_or_404(Question, pk=question_id, exam_id=record.exam_id)
        marked = request.POST.get("marked")
        if marked not in ("true", "false"):
            if wants_json:
                return JsonResponse({"error": "invalid_review_status"}, status=400)
            return HttpResponse("Invalid review status.", status=400)
        want_marked = marked == "true"
        answer = StudentAnswer.objects.filter(attempt=record, question=question).first()
        if want_marked:
            if answer:
                answer.is_marked_for_review = True
                answer.save(update_fields=("is_marked_for_review", "saved_at"))
            else:
                try:
                    StudentAnswer.objects.create(
                        attempt=record, question=question, selected_option=None,
                        is_marked_for_review=True,
                    )
                except IntegrityError:
                    answer = StudentAnswer.objects.get(attempt=record, question=question)
                    answer.is_marked_for_review = True
                    answer.save(update_fields=("is_marked_for_review", "saved_at"))
        elif answer:
            if answer.selected_option is None:
                answer.delete()
            else:
                answer.is_marked_for_review = False
                answer.save(update_fields=("is_marked_for_review", "saved_at"))
        selected = None
        leftover = StudentAnswer.objects.filter(attempt=record, question=question).first()
        if leftover:
            selected = leftover.selected_option
            want_marked = leftover.is_marked_for_review
        else:
            want_marked = False
    if wants_json:
        return JsonResponse(
            {
                "ok": True,
                "question_id": question.pk,
                "marked_for_review": want_marked,
                "selected_option": selected,
            }
        )
    return redirect("exams:attempt", attempt_id=record.pk)


@login_required(login_url="accounts:login")
def submit_confirmation(request, attempt_id):
    profile = _student_profile(request)
    record = _owned_attempt(request, profile, attempt_id)
    if _finish_if_exam_closed(record) or _finish_expired(record):
        record.refresh_from_db()
        return render(request, "exams/attempt_complete.html", {"attempt": record})
    if record.status != ExamAttempt.Status.IN_PROGRESS:
        return render(request, "exams/attempt_complete.html", {"attempt": record})
    question_count = record.exam.questions.count()
    answered_count = record.answers.filter(selected_option__isnull=False).count()
    return render(
        request,
        "exams/submit_confirmation.html",
        {
            "attempt": record,
            "question_count": question_count,
            "answered_count": answered_count,
            "unanswered_count": question_count - answered_count,
        },
    )


@login_required(login_url="accounts:login")
@require_POST
def submit_attempt(request, attempt_id):
    profile = _student_profile(request)
    with transaction.atomic():
        record = _owned_attempt(request, profile, attempt_id, lock=True)
        if record.status == ExamAttempt.Status.IN_PROGRESS:
            now = timezone.now()
            if record.exam.status != Exam.Status.PUBLISHED:
                status = ExamAttempt.Status.REVOKED
            else:
                status = (
                    ExamAttempt.Status.EXPIRED
                    if now >= record.deadline_at
                    else ExamAttempt.Status.SUBMITTED
                )
            record.finalize(status, at=now)
            grade_attempt(record.pk)
    return redirect("exams:attempt_complete", attempt_id=record.pk)


@login_required(login_url="accounts:login")
@require_POST
def timeout_attempt(request, attempt_id):
    profile = _student_profile(request)
    with transaction.atomic():
        record = _owned_attempt(request, profile, attempt_id, lock=True)
        if record.status == ExamAttempt.Status.IN_PROGRESS:
            now = timezone.now()
            if record.exam.status != Exam.Status.PUBLISHED:
                record.finalize(ExamAttempt.Status.REVOKED, at=now)
                grade_attempt(record.pk)
            elif now < record.deadline_at:
                return HttpResponse("The server deadline has not been reached.", status=409)
            else:
                record.finalize(ExamAttempt.Status.EXPIRED, at=now)
                grade_attempt(record.pk)
    return redirect("exams:attempt_complete", attempt_id=record.pk)


@login_required(login_url="accounts:login")
def attempt_complete(request, attempt_id):
    profile = _student_profile(request)
    record = _owned_attempt(request, profile, attempt_id)
    if record.status == ExamAttempt.Status.IN_PROGRESS and (
        _finish_if_exam_closed(record) or _finish_expired(record)
    ):
        record.refresh_from_db()
    if record.status == ExamAttempt.Status.IN_PROGRESS:
        return redirect("exams:attempt", attempt_id=record.pk)
    return render(request, "exams/attempt_complete.html", {"attempt": record})
