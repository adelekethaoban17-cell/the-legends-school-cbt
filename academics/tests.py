from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import UserProfile

from .models import (
    AcademicSession,
    AcademicTerm,
    ClassArm,
    ClassLevel,
    StudentEnrollment,
    Subject,
    TeacherAssignment,
)

User = get_user_model()


class AcademicModelTests(TestCase):
    def setUp(self):
        self.session = AcademicSession.objects.create(
            name="2026/2027",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 31),
            is_active=True,
        )
        self.first_term = AcademicTerm.objects.create(
            session=self.session,
            number=AcademicTerm.Number.FIRST,
            start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 18),
        )
        self.second_term = AcademicTerm.objects.create(
            session=self.session,
            number=AcademicTerm.Number.SECOND,
            start_date=date(2027, 1, 10),
            end_date=date(2027, 4, 2),
        )
        self.level, _ = ClassLevel.objects.get_or_create(code=ClassLevel.Code.JSS1)
        self.arm_a = ClassArm.objects.create(level=self.level, name="A")
        self.subject = Subject.objects.create(code="ENG", name="English")
        self.student = User.objects.create_user(username="academic-student").profile
        self.teacher_user = User.objects.create_user(username="academic-teacher")
        self.teacher_user.profile.role = UserProfile.Role.TEACHER
        self.teacher_user.profile.save()
        self.teacher = self.teacher_user.profile

    def test_class_levels_and_arms_have_expected_codes(self):
        level_three, _ = ClassLevel.objects.get_or_create(code=ClassLevel.Code.JSS3)
        arm_b = ClassArm.objects.create(level=level_three, name="B")
        self.assertEqual(self.arm_a.code, "JSS1A")
        self.assertEqual(arm_b.code, "JSS3B")

    def test_all_six_class_levels_are_valid_and_other_codes_are_rejected(self):
        valid_codes = {"JSS1", "JSS2", "JSS3", "SS1", "SS2", "SS3"}
        self.assertTrue(valid_codes.issubset(set(ClassLevel.objects.values_list("code", flat=True))))
        for code in valid_codes:
            with self.subTest(code=code):
                level = ClassLevel(code=code)
                level.clean_fields()
                level.validate_constraints()

        with self.assertRaises(ValidationError):
            ClassLevel(code="SS4").clean_fields()

    def test_class_arm_is_unique_within_level(self):
        with self.assertRaises(ValidationError):
            ClassArm.objects.create(level=self.level, name="A")

    def test_only_one_academic_session_can_be_active(self):
        with self.assertRaises(ValidationError):
            AcademicSession.objects.create(
                name="2027/2028",
                start_date=date(2027, 9, 1),
                end_date=date(2028, 7, 31),
                is_active=True,
            )

    def test_term_dates_must_be_inside_session(self):
        with self.assertRaises(ValidationError):
            AcademicTerm.objects.create(
                session=self.session,
                number=AcademicTerm.Number.THIRD,
                start_date=date(2027, 8, 1),
                end_date=date(2027, 8, 31),
            )

    def test_teacher_assignment_requires_teacher_role(self):
        with self.assertRaises(ValidationError):
            TeacherAssignment.objects.create(
                teacher=self.student,
                subject=self.subject,
                class_arm=self.arm_a,
                term=self.first_term,
            )

    def test_subject_can_be_assigned_once_per_class_and_term(self):
        assignment = TeacherAssignment.objects.create(
            teacher=self.teacher,
            subject=self.subject,
            class_arm=self.arm_a,
            term=self.first_term,
        )
        self.assertEqual(assignment.teacher, self.teacher)
        with self.assertRaises(ValidationError):
            TeacherAssignment.objects.create(
                teacher=self.teacher,
                subject=self.subject,
                class_arm=self.arm_a,
                term=self.first_term,
            )

    def test_enrollment_requires_student_and_is_unique_per_term(self):
        enrollment = StudentEnrollment.objects.create(
            student=self.student,
            class_arm=self.arm_a,
            term=self.first_term,
        )
        self.assertEqual(enrollment.status, StudentEnrollment.Status.ACTIVE)
        with self.assertRaises(ValidationError):
            StudentEnrollment.objects.create(
                student=self.student,
                class_arm=self.arm_a,
                term=self.first_term,
            )
        with self.assertRaises(ValidationError):
            StudentEnrollment.objects.create(
                student=self.teacher,
                class_arm=self.arm_a,
                term=self.second_term,
            )


class AcademicAdminAccessTests(TestCase):
    def setUp(self):
        self.class_arm = ClassArm.objects.create(
            level=ClassLevel.objects.get(code=ClassLevel.Code.JSS2), name="A"
        )
        self.view_permission = Permission.objects.get(
            content_type__app_label="academics", codename="view_classarm"
        )

    def test_teacher_staff_cannot_view_academic_records_in_admin(self):
        teacher = User.objects.create_user(username="staff-teacher", is_staff=True)
        teacher.profile.role = UserProfile.Role.TEACHER
        teacher.profile.save()
        teacher.user_permissions.add(self.view_permission)
        self.client.force_login(teacher)

        response = self.client.get(reverse("admin:academics_classarm_changelist"))
        self.assertEqual(response.status_code, 403)

    def test_school_administrator_with_permission_can_view_records(self):
        administrator = User.objects.create_user(
            username="staff-administrator", is_staff=True
        )
        administrator.profile.role = UserProfile.Role.ADMINISTRATOR
        administrator.profile.save()
        administrator.user_permissions.add(self.view_permission)
        self.client.force_login(administrator)

        response = self.client.get(reverse("admin:academics_classarm_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "JSS2A")
