from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from accounts.models import UserProfile


class AcademicSession(models.Model):
    name = models.CharField(max_length=20, unique=True, help_text="For example, 2026/2027")
    start_date = models.DateField()
    end_date = models.DateField()
    is_active = models.BooleanField(default=False)

    class Meta:
        ordering = ("-start_date",)
        constraints = [
            models.CheckConstraint(
                condition=Q(start_date__lte=models.F("end_date")),
                name="academics_session_dates_ordered",
            ),
            models.UniqueConstraint(
                fields=("is_active",),
                condition=Q(is_active=True),
                name="academics_one_active_session",
            ),
        ]

    def clean(self):
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValidationError({"end_date": "The end date must be on or after the start date."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class AcademicTerm(models.Model):
    class Number(models.IntegerChoices):
        FIRST = 1, "First term"
        SECOND = 2, "Second term"
        THIRD = 3, "Third term"

    session = models.ForeignKey(AcademicSession, on_delete=models.PROTECT, related_name="terms")
    number = models.PositiveSmallIntegerField(choices=Number.choices)
    start_date = models.DateField()
    end_date = models.DateField()

    class Meta:
        ordering = ("session__start_date", "number")
        constraints = [
            models.UniqueConstraint(
                fields=("session", "number"), name="academics_term_unique_per_session"
            ),
            models.CheckConstraint(
                condition=Q(start_date__lte=models.F("end_date")),
                name="academics_term_dates_ordered",
            ),
            models.CheckConstraint(
                condition=Q(number__in=(1, 2, 3)),
                name="academics_term_number_valid",
            ),
        ]

    def clean(self):
        errors = {}
        if self.start_date and self.end_date and self.start_date > self.end_date:
            errors["end_date"] = "The end date must be on or after the start date."
        if self.session_id and self.start_date and self.end_date:
            session = self.session
            if self.start_date < session.start_date or self.end_date > session.end_date:
                errors["start_date"] = "Term dates must fall within the academic session dates."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.get_number_display()} {self.session.name}"


class ClassLevel(models.Model):
    class Code(models.TextChoices):
        JSS1 = "JSS1", "JSS 1"
        JSS2 = "JSS2", "JSS 2"
        JSS3 = "JSS3", "JSS 3"
        SS1 = "SS1", "SS 1"
        SS2 = "SS2", "SS 2"
        SS3 = "SS3", "SS 3"

    code = models.CharField(max_length=4, choices=Code.choices, unique=True)

    class Meta:
        ordering = ("code",)
        constraints = [
            models.CheckConstraint(
                condition=Q(code__in=("JSS1", "JSS2", "JSS3", "SS1", "SS2", "SS3")),
                name="academics_class_level_valid",
            ),
        ]

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.get_code_display()


class ClassArm(models.Model):
    level = models.ForeignKey(ClassLevel, on_delete=models.PROTECT, related_name="arms")
    name = models.CharField(
        max_length=1,
        validators=[RegexValidator(r"^[A-Z]$", "Use one uppercase letter, such as A or B.")],
    )

    class Meta:
        ordering = ("level__code", "name")
        constraints = [
            models.UniqueConstraint(fields=("level", "name"), name="academics_class_arm_unique")
        ]

    @property
    def code(self):
        return f"{self.level.code}{self.name}"

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.code


class Subject(models.Model):
    code = models.CharField(
        max_length=12,
        unique=True,
        validators=[RegexValidator(r"^[A-Z0-9_-]+$", "Use uppercase letters, numbers, _ or -.")],
    )
    name = models.CharField(max_length=100, unique=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("name",)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class TeacherAssignment(models.Model):
    teacher = models.ForeignKey(
        UserProfile,
        on_delete=models.PROTECT,
        related_name="teaching_assignments",
        limit_choices_to={"role": UserProfile.Role.TEACHER},
    )
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="teacher_assignments")
    class_arm = models.ForeignKey(
        ClassArm, on_delete=models.PROTECT, related_name="teacher_assignments"
    )
    term = models.ForeignKey(AcademicTerm, on_delete=models.PROTECT, related_name="teacher_assignments")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("term", "class_arm", "subject")
        constraints = [
            models.UniqueConstraint(
                fields=("class_arm", "subject", "term"),
                name="academics_assignment_unique_class_subject_term",
            ),
        ]
        indexes = [models.Index(fields=("teacher", "term"), name="academics_teacher_term_idx")]

    def clean(self):
        if self.teacher_id and self.teacher.role != UserProfile.Role.TEACHER:
            raise ValidationError({"teacher": "The selected account does not have the teacher role."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.subject} · {self.class_arm} · {self.term}"


class StudentEnrollment(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"
        TRANSFERRED = "transferred", "Transferred"

    student = models.ForeignKey(
        UserProfile,
        on_delete=models.PROTECT,
        related_name="enrollments",
        limit_choices_to={"role": UserProfile.Role.STUDENT},
    )
    class_arm = models.ForeignKey(ClassArm, on_delete=models.PROTECT, related_name="enrollments")
    term = models.ForeignKey(AcademicTerm, on_delete=models.PROTECT, related_name="enrollments")
    enrolled_on = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)

    class Meta:
        ordering = ("class_arm", "student__user__last_name", "student__user__first_name")
        constraints = [
            models.UniqueConstraint(
                fields=("student", "term"), name="academics_student_unique_enrollment_term"
            ),
        ]
        indexes = [
            models.Index(fields=("class_arm", "term", "status"), name="academics_enroll_cls_term_idx")
        ]

    def clean(self):
        if self.student_id and self.student.role != UserProfile.Role.STUDENT:
            raise ValidationError({"student": "The selected account does not have the student role."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.student} · {self.class_arm} · {self.term}"
