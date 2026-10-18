from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from exams.models import Exam, ExamAttempt, StudentAnswer

from .models import Result

FINAL_ATTEMPT_STATUSES = (
    ExamAttempt.Status.SUBMITTED,
    ExamAttempt.Status.EXPIRED,
    ExamAttempt.Status.REVOKED,
)


def grade_attempt(attempt_or_id):
    """Create one immutable result for a finalized attempt; repeated calls are safe."""
    attempt_id = getattr(attempt_or_id, "pk", attempt_or_id)
    with transaction.atomic():
        attempt = ExamAttempt.objects.select_for_update().select_related("exam").get(pk=attempt_id)
        if attempt.status not in FINAL_ATTEMPT_STATUSES:
            raise ValidationError("Only a finalized attempt can be graded.")
        existing = Result.objects.select_for_update().filter(attempt=attempt).first()
        if existing:
            return existing, False

        questions = list(attempt.exam.questions.values_list("id", "marks", "correct_option"))
        if not questions:
            raise ValidationError("An exam must have questions before an attempt can be graded.")
        selected = dict(
            StudentAnswer.objects.filter(attempt=attempt)
            .exclude(selected_option__isnull=True)
            .values_list("question_id", "selected_option")
        )
        correct = incorrect = unanswered = marks_awarded = total_marks = 0
        for question_id, marks, correct_option in questions:
            total_marks += marks
            choice = selected.get(question_id)
            if choice is None:
                unanswered += 1
            elif choice == correct_option:
                correct += 1
                marks_awarded += marks
            else:
                incorrect += 1

        percentage = (Decimal(marks_awarded * 100) / Decimal(total_marks)).quantize(
            Decimal("0.01")
        )
        result = Result.objects.create(
            attempt=attempt,
            total_questions=len(questions),
            correct_answers=correct,
            incorrect_answers=incorrect,
            unanswered_questions=unanswered,
            marks_awarded=marks_awarded,
            total_marks=total_marks,
            percentage=percentage,
            passed=marks_awarded >= attempt.exam.pass_mark,
        )
        return result, True


def finalize_and_grade_overdue_attempts(now=None, batch_size=500):
    """Finalize overdue/closed attempts and grade terminal attempts missing results."""
    now = now or timezone.now()
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    candidates = (
        ExamAttempt.objects.filter(
            Q(status=ExamAttempt.Status.IN_PROGRESS)
            & (Q(deadline_at__lte=now) | ~Q(exam__status=Exam.Status.PUBLISHED))
        )
        | ExamAttempt.objects.filter(
            status__in=FINAL_ATTEMPT_STATUSES,
            result__isnull=True,
        )
    ).order_by("deadline_at", "pk").values_list("pk", flat=True).distinct()[:batch_size]

    finalized = graded = processed = 0
    for attempt_id in candidates:
        with transaction.atomic():
            attempt = (
                ExamAttempt.objects.select_for_update()
                .select_related("exam")
                .filter(pk=attempt_id)
                .first()
            )
            if not attempt:
                continue
            if attempt.status == ExamAttempt.Status.IN_PROGRESS:
                if attempt.exam.status != Exam.Status.PUBLISHED:
                    attempt.finalize(ExamAttempt.Status.REVOKED, at=now)
                elif now >= attempt.deadline_at:
                    attempt.finalize(ExamAttempt.Status.EXPIRED, at=now)
                else:
                    continue
                finalized += 1
            if attempt.status in FINAL_ATTEMPT_STATUSES:
                _result, created = grade_attempt(attempt.pk)
                graded += int(created)
                processed += 1
    return {"finalized": finalized, "graded": graded, "processed": processed}
