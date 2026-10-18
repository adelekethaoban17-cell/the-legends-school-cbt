from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class UserProfile(models.Model):
    class Role(models.TextChoices):
        STUDENT = "student", "Student"
        TEACHER = "teacher", "Teacher"
        ADMINISTRATOR = "administrator", "Administrator"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.STUDENT)
    registration_number = models.CharField(
        max_length=32,
        blank=True,
        null=True,
        unique=True,
        help_text="Used for student accounts. Leave blank for staff accounts.",
    )
    surname_password_login = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(role__in=("student", "teacher", "administrator")),
                name="accounts_profile_role_valid",
            ),
        ]

    def clean(self):
        if self.registration_number:
            self.registration_number = self.registration_number.strip().upper() or None
        else:
            self.registration_number = None
        if self.role != self.Role.STUDENT and self.registration_number:
            raise ValidationError(
                {"registration_number": "Only student accounts may have a registration number."}
            )

    def save(self, *args, **kwargs):
        if self.registration_number:
            self.registration_number = self.registration_number.strip().upper() or None
        else:
            self.registration_number = None
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} ({self.get_role_display()})"
