from datetime import timedelta
from hashlib import sha256
from pathlib import PurePosixPath

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from accounts.models import UserProfile
from academics.models import ClassLevel, Subject, TeacherAssignment

from .images import validate_question_image


class MultipleChoiceOption(models.TextChoices):
    A = "A", "A"
    B = "B", "B"
    C = "C", "C"
    D = "D", "D"


def normalize_mcq_content(instance):
    errors = {}
    if instance.question_text:
        instance.question_text = instance.question_text.strip()
    if not instance.question_text:
        errors["question_text"] = "Enter the question text."

    option_fields = ("option_a", "option_b", "option_c", "option_d")
    normalized_options = []
    for field in option_fields:
        value = getattr(instance, field) or ""
        normalized = " ".join(value.split())
        setattr(instance, field, normalized)
        if not normalized:
            errors[field] = "Each answer option must contain text."
        normalized_options.append(normalized.casefold())
    if not errors and len(set(normalized_options)) != len(normalized_options):
        errors["option_a"] = "The four answer options must be different."
    if instance.correct_option and instance.correct_option not in MultipleChoiceOption.values:
        errors["correct_option"] = "Choose one correct option: A, B, C, or D."
    if errors:
        raise ValidationError(errors)


def mcq_fingerprint(question_text, option_a, option_b, option_c, option_d):
    payload = "\n".join(
        [
            " ".join((question_text or "").split()).casefold(),
            " ".join((option_a or "").split()).casefold(),
            " ".join((option_b or "").split()).casefold(),
            " ".join((option_c or "").split()).casefold(),
            " ".join((option_d or "").split()).casefold(),
        ]
    )
    return sha256(payload.encode("utf-8")).hexdigest()


class Exam(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        CLOSED = "closed", "Closed"

    title = models.CharField(max_length=160)
    instructions = models.TextField()
    assignment = models.ForeignKey(
        TeacherAssignment,
        on_delete=models.PROTECT,
        related_name="exams",
    )
    created_by = models.ForeignKey(
        UserProfile,
        on_delete=models.PROTECT,
        related_name="created_exams",
    )
    opens_at = models.DateTimeField()
    closes_at = models.DateTimeField()
    duration_minutes = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(480)]
    )
    pass_mark = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    published_at = models.DateTimeField(null=True, blank=True, editable=False)
    closed_at = models.DateTimeField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-opens_at", "title")
        constraints = [
            models.CheckConstraint(
                condition=Q(opens_at__lt=models.F("closes_at")),
                name="exams_schedule_dates_ordered",
            ),
            models.CheckConstraint(
                condition=Q(duration_minutes__gte=1) & Q(duration_minutes__lte=480),
                name="exams_duration_range_valid",
            ),
            models.CheckConstraint(
                condition=Q(pass_mark__gte=0),
                name="exams_pass_mark_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(status__in=("draft", "published", "closed")),
                name="exams_status_valid",
            ),
        ]
        indexes = [
            models.Index(fields=("status", "opens_at"), name="exams_status_open_idx"),
        ]

    @property
    def class_arm(self):
        return self.assignment.class_arm

    @property
    def subject(self):
        return self.assignment.subject

    @property
    def term(self):
        return self.assignment.term

    @property
    def total_marks(self):
        if not self.pk:
            return 0
        return sum(self.questions.values_list("marks", flat=True))

    def can_be_managed_by(self, user):
        if not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        profile = getattr(user, "profile", None)
        if profile is None:
            return False
        if profile.role == UserProfile.Role.ADMINISTRATOR:
            return True
        return (
            profile.role == UserProfile.Role.TEACHER
            and self.assignment.teacher_id == profile.pk
        )

    def clean(self):
        errors = {}
        if self.opens_at and self.closes_at:
            if self.opens_at >= self.closes_at:
                errors["closes_at"] = "The closing time must be after the opening time."
            if self.duration_minutes and self.duration_minutes > 0:
                available = self.closes_at - self.opens_at
                if available < timedelta(minutes=self.duration_minutes):
                    errors["duration_minutes"] = (
                        "The exam duration must fit inside its scheduled availability window."
                    )

        if self.assignment_id and self.created_by_id:
            if self.created_by.role == UserProfile.Role.TEACHER:
                if self.assignment.teacher_id != self.created_by_id:
                    errors["assignment"] = "Teachers may use only their own teaching assignments."
            elif self.created_by.role != UserProfile.Role.ADMINISTRATOR:
                errors["created_by"] = "Only a teacher or administrator may create an exam."

        if self.status in (self.Status.PUBLISHED, self.Status.CLOSED):
            if not self.published_at:
                errors["published_at"] = "A published exam must have a publication timestamp."
            if self.pk:
                question_count = self.questions.count()
                total_marks = self.total_marks
                if question_count == 0:
                    errors["status"] = "Add at least one valid question before publishing."
                elif self.pass_mark > total_marks:
                    errors["pass_mark"] = "The pass mark cannot exceed the total available marks."

        if self.status == self.Status.CLOSED and not self.closed_at:
            errors["closed_at"] = "A closed exam must have a closing timestamp."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk:
            previous = type(self).objects.filter(pk=self.pk).first()
            if previous and previous.status != self.Status.DRAFT:
                frozen_fields = (
                    "title",
                    "instructions",
                    "assignment_id",
                    "opens_at",
                    "closes_at",
                    "duration_minutes",
                    "pass_mark",
                )
                if any(getattr(previous, name) != getattr(self, name) for name in frozen_fields):
                    raise ValidationError("Published exam details cannot be edited.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def publish(self):
        if not self.pk:
            raise ValidationError("Save the draft exam before publishing it.")
        if self.status != self.Status.DRAFT:
            raise ValidationError("Only a draft exam can be published.")
        self.status = self.Status.PUBLISHED
        self.published_at = timezone.now()
        try:
            self.full_clean()
            self.save()
        except ValidationError:
            self.status = self.Status.DRAFT
            self.published_at = None
            raise

    def close(self):
        if self.status != self.Status.PUBLISHED:
            raise ValidationError("Only a published exam can be closed.")
        self.status = self.Status.CLOSED
        self.closed_at = timezone.now()
        self.save()

    def __str__(self):
        return self.title


class BankQuestion(models.Model):
    class Difficulty(models.TextChoices):
        EASY = "easy", "Easy"
        MEDIUM = "medium", "Medium"
        HARD = "hard", "Hard"

    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="bank_questions")
    class_level = models.ForeignKey(
        ClassLevel, on_delete=models.PROTECT, related_name="bank_questions"
    )
    topic = models.CharField(max_length=80)
    difficulty = models.CharField(
        max_length=8, choices=Difficulty.choices, default=Difficulty.MEDIUM
    )
    question_text = models.TextField()
    option_a = models.CharField(max_length=500)
    option_b = models.CharField(max_length=500)
    option_c = models.CharField(max_length=500)
    option_d = models.CharField(max_length=500)
    correct_option = models.CharField(max_length=1, choices=MultipleChoiceOption.choices)
    default_marks = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
    )
    image = models.FileField(
        upload_to="question-bank/",
        blank=True,
        null=True,
        validators=[validate_question_image],
    )
    content_fingerprint = models.CharField(max_length=64, editable=False)
    created_by = models.ForeignKey(
        UserProfile, on_delete=models.PROTECT, related_name="bank_questions"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("subject__name", "class_level__code", "topic", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("subject", "class_level", "content_fingerprint"),
                name="exams_bank_question_unique_content",
            ),
            models.CheckConstraint(
                condition=Q(correct_option__in=("A", "B", "C", "D")),
                name="exams_bank_correct_option_valid",
            ),
            models.CheckConstraint(
                condition=Q(difficulty__in=("easy", "medium", "hard")),
                name="exams_bank_difficulty_valid",
            ),
            models.CheckConstraint(
                condition=Q(default_marks__gte=1) & Q(default_marks__lte=100),
                name="exams_bank_marks_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=("subject", "class_level", "topic"),
                name="exams_bank_subject_level_idx",
            ),
        ]

    def can_be_managed_by(self, user):
        if not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        profile = getattr(user, "profile", None)
        if profile is None:
            return False
        if profile.role == UserProfile.Role.ADMINISTRATOR:
            return True
        if profile.role != UserProfile.Role.TEACHER:
            return False
        return TeacherAssignment.objects.filter(
            teacher=profile,
            subject=self.subject,
            class_arm__level=self.class_level,
        ).exists()

    def clean(self):
        if self.topic:
            self.topic = " ".join(self.topic.split())
        if not self.topic:
            raise ValidationError({"topic": "Enter a topic, such as Algebra or Photosynthesis."})
        normalize_mcq_content(self)
        self.content_fingerprint = mcq_fingerprint(
            self.question_text, self.option_a, self.option_b, self.option_c, self.option_d
        )

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.subject.code} · {self.class_level.code} · {self.topic}"


class Question(models.Model):
    class Option(models.TextChoices):
        A = "A", "A"
        B = "B", "B"
        C = "C", "C"
        D = "D", "D"

    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="questions")
    bank_question = models.ForeignKey(
        "BankQuestion",
        on_delete=models.PROTECT,
        related_name="exam_questions",
        null=True,
        blank=True,
    )
    order = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    question_text = models.TextField()
    option_a = models.CharField(max_length=500)
    option_b = models.CharField(max_length=500)
    option_c = models.CharField(max_length=500)
    option_d = models.CharField(max_length=500)
    correct_option = models.CharField(max_length=1, choices=Option.choices)
    marks = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
    )
    image = models.FileField(
        upload_to="exam-questions/",
        blank=True,
        null=True,
        validators=[validate_question_image],
    )

    class Meta:
        ordering = ("order",)
        constraints = [
            models.UniqueConstraint(fields=("exam", "order"), name="exams_question_order_unique"),
            models.UniqueConstraint(
                fields=("exam", "bank_question"),
                condition=Q(bank_question__isnull=False),
                name="exams_one_bank_question_per_exam",
            ),
            models.CheckConstraint(
                condition=Q(order__gte=1), name="exams_question_order_positive"
            ),
            models.CheckConstraint(
                condition=Q(marks__gte=1) & Q(marks__lte=100), name="exams_question_marks_valid"
            ),
            models.CheckConstraint(
                condition=Q(correct_option__in=("A", "B", "C", "D")),
                name="exams_correct_option_valid",
            ),
        ]

    def copy_from_bank(self):
        source = self.bank_question
        if source is None:
            return
        self.question_text = source.question_text
        self.option_a = source.option_a
        self.option_b = source.option_b
        self.option_c = source.option_c
        self.option_d = source.option_d
        self.correct_option = source.correct_option
        self.marks = source.default_marks
        self.image = source.image

    def clean(self):
        if self.bank_question_id and not self.question_text:
            self.copy_from_bank()
            if not self.marks:
                self.marks = self.bank_question.default_marks
        normalize_mcq_content(self)
        if self.exam_id and self.exam.status != Exam.Status.DRAFT:
            raise ValidationError("Questions cannot be changed after an exam is published.")
        if self.bank_question_id and self.exam_id:
            if self.bank_question.subject_id != self.exam.assignment.subject_id:
                raise ValidationError(
                    {"bank_question": "This bank question belongs to a different subject."}
                )
            if self.bank_question.class_level_id != self.exam.assignment.class_arm.level_id:
                raise ValidationError(
                    {"bank_question": "This bank question belongs to a different class level."}
                )

    def save(self, *args, **kwargs):
        is_new = self._state.adding
        self.full_clean()
        source = self.bank_question if self.bank_question_id else None
        if is_new and source and source.image and self.image:
            with source.image.open("rb") as image_file:
                image_copy = ContentFile(
                    image_file.read(), name=PurePosixPath(source.image.name).name
                )
            self.image = image_copy
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.exam.status != Exam.Status.DRAFT:
            raise ValidationError("Questions cannot be deleted after an exam is published.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.exam.title} · Question {self.order}"


class ExamAttempt(models.Model):
    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress", "In progress"
        SUBMITTED = "submitted", "Submitted"
        EXPIRED = "expired", "Expired"
        REVOKED = "revoked", "Closed by school"

    exam = models.ForeignKey(Exam, on_delete=models.PROTECT, related_name="attempts")
    student = models.ForeignKey(
        UserProfile, on_delete=models.PROTECT, related_name="exam_attempts"
    )
    started_at = models.DateTimeField()
    deadline_at = models.DateTimeField()
    question_order = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.IN_PROGRESS
    )
    submitted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-started_at",)
        constraints = [
            models.UniqueConstraint(
                fields=("exam", "student"), name="exams_one_attempt_per_student"
            ),
            models.CheckConstraint(
                condition=Q(started_at__lt=models.F("deadline_at")),
                name="exams_attempt_deadline_after_start",
            ),
            models.CheckConstraint(
                condition=Q(status__in=("in_progress", "submitted", "expired", "revoked")),
                name="exams_attempt_status_valid",
            ),
        ]
        indexes = [models.Index(fields=("student", "status"), name="exams_attempt_student_idx")]

    def clean(self):
        errors = {}
        if self.student_id and self.student.role != UserProfile.Role.STUDENT:
            errors["student"] = "Only student accounts can start an exam."
        if self.exam_id and self.student_id:
            eligible = self.student.enrollments.filter(
                class_arm=self.exam.assignment.class_arm,
                term=self.exam.assignment.term,
                status="active",
            ).exists()
            if not eligible:
                errors["student"] = "The student is not actively enrolled in this exam's class and term."
        if self.exam_id and self.started_at and self.deadline_at:
            if (
                self.status == self.Status.IN_PROGRESS
                and self.exam.status != Exam.Status.PUBLISHED
            ):
                errors["exam"] = "Only a published exam can have a student attempt."
            if not self.exam.opens_at <= self.started_at < self.exam.closes_at:
                errors["started_at"] = "The attempt must start within the exam schedule."
            expected_deadline = min(
                self.started_at + timedelta(minutes=self.exam.duration_minutes),
                self.exam.closes_at,
            )
            if self.deadline_at > expected_deadline:
                errors["deadline_at"] = "The attempt deadline cannot exceed the exam's limits."
        if self.status == self.Status.IN_PROGRESS and self.submitted_at:
            errors["submitted_at"] = "An in-progress attempt cannot have a submission time."
        if self.status in (self.Status.SUBMITTED, self.Status.EXPIRED, self.Status.REVOKED) and not self.submitted_at:
            errors["submitted_at"] = "A finalized attempt must record its finalization time."
        if self.status == self.Status.SUBMITTED and self.submitted_at and self.submitted_at >= self.deadline_at:
            errors["submitted_at"] = "The attempt cannot be submitted after its deadline."
        if self.status == self.Status.EXPIRED and self.submitted_at and self.submitted_at < self.deadline_at:
            errors["submitted_at"] = "An attempt cannot expire before its deadline."
        if errors:
            raise ValidationError(errors)

    @property
    def is_past_deadline(self):
        return timezone.now() >= self.deadline_at

    def finalize(self, status=Status.SUBMITTED, at=None):
        if self.status != self.Status.IN_PROGRESS:
            return False
        self.status = status
        self.submitted_at = at or timezone.now()
        self.full_clean()
        self.save(update_fields=("status", "submitted_at"))
        return True

    def save(self, *args, **kwargs):
        if self.pk:
            previous = type(self).objects.filter(pk=self.pk).first()
            if previous:
                if previous.status != self.Status.IN_PROGRESS:
                    raise ValidationError("A finalized attempt cannot be changed.")
                if any(
                    getattr(previous, field) != getattr(self, field)
                    for field in ("exam_id", "student_id", "started_at", "deadline_at")
                ):
                    raise ValidationError("Attempt identity and deadline cannot be changed.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.student} · {self.exam} · {self.get_status_display()}"


class StudentAnswer(models.Model):
    attempt = models.ForeignKey(
        ExamAttempt, on_delete=models.CASCADE, related_name="answers"
    )
    question = models.ForeignKey(Question, on_delete=models.PROTECT, related_name="student_answers")
    selected_option = models.CharField(
        max_length=1, choices=Question.Option.choices, null=True, blank=True
    )
    answer_version = models.PositiveBigIntegerField(default=0)
    last_save_token = models.CharField(max_length=36, null=True, blank=True, editable=False)
    is_marked_for_review = models.BooleanField(default=False)
    saved_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("question__order",)
        constraints = [
            models.UniqueConstraint(
                fields=("attempt", "question"), name="exams_one_answer_per_question"
            ),
            models.CheckConstraint(
                condition=Q(selected_option__isnull=True)
                | Q(selected_option__in=("A", "B", "C", "D")),
                name="exams_answer_option_valid",
            ),
            models.CheckConstraint(
                condition=Q(selected_option__isnull=False) | Q(is_marked_for_review=True),
                name="exams_answer_has_state",
            ),
        ]

    def clean(self):
        errors = {}
        if self.attempt_id and self.question_id:
            if self.attempt.exam_id != self.question.exam_id:
                errors["question"] = "This question does not belong to the attempted exam."
            if self.attempt.status != ExamAttempt.Status.IN_PROGRESS:
                errors["attempt"] = "Answers cannot be changed after an attempt is finalized."
            elif self.attempt.is_past_deadline:
                errors["attempt"] = "The deadline has passed; this attempt is no longer editable."
        if self.selected_option and self.selected_option not in Question.Option.values:
            errors["selected_option"] = "Choose one of the listed answer options."
        if self.selected_option is None and not self.is_marked_for_review:
            errors["selected_option"] = "Save an answer or mark the question for review."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.attempt.status != ExamAttempt.Status.IN_PROGRESS:
            raise ValidationError("Answers cannot be deleted after an attempt is finalized.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.attempt} · Question {self.question.order}"
