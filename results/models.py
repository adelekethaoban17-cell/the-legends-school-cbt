from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import UserProfile
from exams.models import ExamAttempt


class Result(models.Model):
    attempt = models.OneToOneField(
        ExamAttempt, on_delete=models.PROTECT, related_name="result"
    )
    total_questions = models.PositiveSmallIntegerField()
    correct_answers = models.PositiveSmallIntegerField()
    incorrect_answers = models.PositiveSmallIntegerField()
    unanswered_questions = models.PositiveSmallIntegerField()
    marks_awarded = models.PositiveIntegerField()
    total_marks = models.PositiveIntegerField()
    percentage = models.DecimalField(max_digits=5, decimal_places=2)
    passed = models.BooleanField()
    graded_at = models.DateTimeField(default=timezone.now, editable=False)
    published_at = models.DateTimeField(null=True, blank=True, editable=False)
    published_by = models.ForeignKey(
        UserProfile,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="published_exam_results",
        editable=False,
    )

    class Meta:
        ordering = ("attempt__exam__title", "attempt__student__user__last_name")
        constraints = [
            models.CheckConstraint(
                condition=Q(total_questions__gt=0), name="results_questions_positive"
            ),
            models.CheckConstraint(
                condition=Q(marks_awarded__lte=models.F("total_marks")),
                name="results_marks_within_total",
            ),
            models.CheckConstraint(
                condition=Q(percentage__gte=0) & Q(percentage__lte=100),
                name="results_percentage_range_valid",
            ),
            models.CheckConstraint(
                condition=Q(total_questions=models.F("correct_answers")
                            + models.F("incorrect_answers")
                            + models.F("unanswered_questions")),
                name="results_question_counts_sum",
            ),
        ]

    @property
    def is_published(self):
        return self.published_at is not None

    def clean(self):
        errors = {}
        if self.attempt_id and self.attempt.status not in (
            ExamAttempt.Status.SUBMITTED,
            ExamAttempt.Status.EXPIRED,
            ExamAttempt.Status.REVOKED,
        ):
            errors["attempt"] = "Only finalized attempts can be graded."
        if self.total_questions != (
            self.correct_answers + self.incorrect_answers + self.unanswered_questions
        ):
            errors["total_questions"] = "Question counts must add up to the exam question count."
        if self.total_marks and self.marks_awarded <= self.total_marks:
            expected_percentage = (
                Decimal(self.marks_awarded * 100) / Decimal(self.total_marks)
            ).quantize(Decimal("0.01"))
            if self.percentage != expected_percentage:
                errors["percentage"] = "Percentage must match the marks awarded."
        if self.attempt_id and self.passed != (
            self.marks_awarded >= self.attempt.exam.pass_mark
        ):
            errors["passed"] = "Pass status must match the exam's configured pass mark."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk:
            previous = type(self).objects.filter(pk=self.pk).first()
            if previous:
                locked_fields = (
                    "attempt_id", "total_questions", "correct_answers", "incorrect_answers",
                    "unanswered_questions", "marks_awarded", "total_marks", "percentage",
                    "passed", "graded_at",
                )
                if any(getattr(previous, field) != getattr(self, field) for field in locked_fields):
                    raise ValidationError("A graded result cannot be edited.")
        self.full_clean()
        return super().save(*args, **kwargs)

    @staticmethod
    def _require_administrator(actor):
        if not actor or not actor.is_active:
            raise PermissionDenied("An active administrator must control result publication.")
        if actor.is_superuser:
            return
        if not actor.is_staff:
            raise PermissionDenied("Result publication requires administrator staff access.")
        profile = getattr(actor, "profile", None)
        if not profile or profile.role != UserProfile.Role.ADMINISTRATOR:
            raise PermissionDenied("Only an administrator can publish or withhold results.")

    def publish(self, actor):
        self._require_administrator(actor)
        with transaction.atomic():
            result = type(self).objects.select_for_update().get(pk=self.pk)
            if result.published_at is None:
                result.published_at = timezone.now()
                result.published_by = getattr(actor, "profile", None)
                result.save(update_fields=("published_at", "published_by"))
        self.refresh_from_db()

    def withhold(self, actor):
        self._require_administrator(actor)
        with transaction.atomic():
            result = type(self).objects.select_for_update().get(pk=self.pk)
            if result.published_at is not None:
                result.published_at = None
                result.published_by = None
                result.save(update_fields=("published_at", "published_by"))
        self.refresh_from_db()

    def __str__(self):
        return f"{self.attempt.student} · {self.attempt.exam} · {self.percentage}%"
