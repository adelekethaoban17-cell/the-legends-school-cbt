from datetime import date

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from academics.models import AcademicSession, AcademicTerm, ClassArm, ClassLevel, StudentEnrollment
from accounts.models import UserProfile

User = get_user_model()


class BulkStudentRegistrationTests(TestCase):
    def setUp(self):
        self.session = AcademicSession.objects.create(
            name="2026/2027",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 31),
        )
        self.term = AcademicTerm.objects.create(
            session=self.session,
            number=AcademicTerm.Number.FIRST,
            start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 18),
        )
        level = ClassLevel.objects.get(code=ClassLevel.Code.JSS1)
        self.class_arm = ClassArm.objects.create(level=level, name="A")
        self.admin = User.objects.create_user(
            username="bulk-admin", password="admin-password-123", is_staff=True
        )
        self.admin.profile.role = UserProfile.Role.ADMINISTRATOR
        self.admin.profile.save()
        self.url = reverse("accounts:bulk_student_registration")
        self.client.force_login(self.admin)

    @staticmethod
    def csv_file(contents, name="students.csv"):
        return SimpleUploadedFile(name, contents.encode("utf-8"), content_type="text/csv")

    def preview(self, contents):
        return self.client.post(
            self.url,
            {
                "class_arm": self.class_arm.pk,
                "term": self.term.pk,
                "csv_file": self.csv_file(contents),
            },
        )

    def commit(self, response):
        return self.client.post(
            self.url,
            {"action": "import", "preview_token": response.context["preview_token"]},
        )

    def test_preview_then_import_creates_student_and_active_enrollment(self):
        response = self.preview(
            "first_name,surname,registration_number\namina,bello,tls-2026-001\n"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Review before importing")
        self.assertFalse(User.objects.filter(username="TLS-2026-001").exists())

        result = self.commit(response)
        self.assertContains(result, "Accounts created: 1")
        self.assertContains(result, "Enrollments created: 1")
        student = User.objects.get(username="TLS-2026-001")
        student.refresh_from_db()
        self.assertEqual(student.first_name, "Amina")
        self.assertEqual(student.last_name, "Bello")
        self.assertTrue(student.check_password("bello"))
        self.assertEqual(student.profile.role, UserProfile.Role.STUDENT)
        self.assertEqual(student.profile.registration_number, "TLS-2026-001")
        self.assertTrue(student.profile.surname_password_login)
        enrollment = StudentEnrollment.objects.get(student=student.profile)
        self.assertEqual(enrollment.class_arm, self.class_arm)
        self.assertEqual(enrollment.term, self.term)
        self.assertEqual(enrollment.status, StudentEnrollment.Status.ACTIVE)

    def test_duplicate_rows_are_skipped_without_overwriting_existing_account(self):
        existing = User.objects.create_user(
            username="TLS-EXISTING", password="keep-this-password", first_name="Old"
        )
        existing.profile.registration_number = "TLS-EXISTING"
        existing.profile.save()
        StudentEnrollment.objects.create(
            student=existing.profile, class_arm=self.class_arm, term=self.term
        )
        response = self.preview(
            "first_name,surname,registration_number\n"
            "New,Student,TLS-EXISTING\n"
            "First,Duplicate,TLS-NEW-001\n"
            "Second,Duplicate,tls-new-001\n"
        )
        self.assertEqual(response.status_code, 200)
        result = self.commit(response)
        self.assertContains(result, "Accounts created: 1")
        self.assertContains(result, "Enrollments created: 1")
        self.assertContains(result, "Existing or duplicate rows skipped: 2")
        existing.refresh_from_db()
        self.assertEqual(existing.first_name, "Old")
        self.assertTrue(existing.check_password("keep-this-password"))
        self.assertEqual(StudentEnrollment.objects.filter(term=self.term).count(), 2)

    def test_invalid_rows_are_reported_while_valid_rows_import_atomically(self):
        response = self.preview(
            "first_name,surname,registration_number\n"
            "Valid,Student,TLS-VALID-001\n"
            "Missing,,TLS-BAD-001\n"
            "Bad,Number,TLS BAD 002\n"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Surname is required")
        self.assertContains(response, "valid as a username")
        result = self.commit(response)
        self.assertContains(result, "Accounts created: 1")
        self.assertContains(result, "Failed rows: 2")
        self.assertEqual(User.objects.filter(username="TLS-VALID-001").count(), 1)
        self.assertFalse(User.objects.filter(username="TLS-BAD-001").exists())
        self.assertTrue(result.context["report_id"])

        report = self.client.get(
            reverse(
                "accounts:bulk_student_registration_error_report",
                args=(result.context["report_id"],),
            )
        )
        self.assertEqual(report.status_code, 200)
        self.assertIn(b"registration_number", report.content)
        self.assertIn(b"TLS-BAD-001", report.content)

    def test_invalid_file_header_creates_no_records(self):
        response = self.preview("name,registration\nA Student,TLS-001\n")
        self.assertContains(response, "Use exactly these column headings")
        self.assertEqual(User.objects.filter(username="TLS-001").count(), 0)
        self.assertEqual(StudentEnrollment.objects.count(), 0)

    def test_file_size_and_row_limits_are_enforced(self):
        oversized = self.client.post(
            self.url,
            {
                "class_arm": self.class_arm.pk,
                "term": self.term.pk,
                "csv_file": self.csv_file("x" * 1_000_001),
            },
        )
        self.assertContains(oversized, "1 MB or smaller")

        rows = ["first_name,surname,registration_number"]
        rows.extend(f"First,Last,TLS-{index:04}" for index in range(501))
        too_many = self.preview("\n".join(rows))
        self.assertContains(too_many, "no more than 500 student rows")
        self.assertEqual(User.objects.filter(username__startswith="TLS-").count(), 0)

    def test_template_download_contains_expected_columns(self):
        response = self.client.get(reverse("accounts:bulk_student_registration_template"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"first_name,surname,registration_number", response.content)

    def test_feature_requires_administrator_role(self):
        teacher = User.objects.create_user(
            username="bulk-teacher", password="teacher-password-123"
        )
        teacher.profile.role = UserProfile.Role.TEACHER
        teacher.profile.save()
        self.client.force_login(teacher)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)

        self.client.logout()
        anonymous_response = self.client.get(self.url)
        self.assertEqual(anonymous_response.status_code, 302)

    def test_import_requires_csrf(self):
        from django.test import Client

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        response = csrf_client.post(
            self.url,
            {
                "class_arm": self.class_arm.pk,
                "term": self.term.pk,
                "csv_file": self.csv_file(
                    "first_name,surname,registration_number\nA,B,TLS-CSRF-001\n"
                ),
            },
        )
        self.assertEqual(response.status_code, 403)


class ImportedSurnamePasswordTests(TestCase):
    def setUp(self):
        session = AcademicSession.objects.create(
            name="2027/2028",
            start_date=date(2027, 9, 1),
            end_date=date(2028, 7, 31),
        )
        term = AcademicTerm.objects.create(
            session=session,
            number=AcademicTerm.Number.FIRST,
            start_date=date(2027, 9, 1),
            end_date=date(2027, 12, 18),
        )
        arm = ClassArm.objects.create(
            level=ClassLevel.objects.get(code=ClassLevel.Code.JSS1), name="B"
        )
        administrator = User.objects.create_user(
            username="password-admin", password="admin-password-123", is_staff=True
        )
        administrator.profile.role = UserProfile.Role.ADMINISTRATOR
        administrator.profile.save()
        self.client.force_login(administrator)
        upload = SimpleUploadedFile(
            "students.csv",
            b"first_name,surname,registration_number\nMira,Stone,TLS-PASSWORD-001\n",
            content_type="text/csv",
        )
        preview = self.client.post(
            reverse("accounts:bulk_student_registration"),
            {"class_arm": arm.pk, "term": term.pk, "csv_file": upload},
        )
        imported = self.client.post(
            reverse("accounts:bulk_student_registration"),
            {
                "action": "import",
                "preview_token": preview.context["preview_token"],
            },
        )
        self.assertContains(imported, "Accounts created: 1")
        self.client.logout()
        for password in ("stone",):
            with self.subTest(password_case=password):
                response = self.client.post(
                    reverse("accounts:login"),
                    {"username": "TLS-PASSWORD-001", "password": password},
                )
                self.assertEqual(response.status_code, 302)
                self.assertIn("_auth_user_id", self.client.session)
                self.client.logout()
        rejected = self.client.post(
            reverse("accounts:login"),
            {"username": "TLS-PASSWORD-001", "password": "Stone"},
        )
        self.assertEqual(rejected.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_student_cannot_change_password_but_admin_can_reset_it(self):
        student = User.objects.create_user(
            username="TLS-RESET-001", password="Surname", last_name="Surname"
        )
        student.profile.registration_number = "TLS-RESET-001"
        student.profile.surname_password_login = True
        student.profile.save()
        self.client.force_login(student)
        self.assertEqual(
            self.client.get(reverse("accounts:password_change")).status_code,
            403,
        )

        teacher = User.objects.create_user(
            username="reset-teacher", password="teacher-safe-password", is_staff=True
        )
        teacher.profile.role = UserProfile.Role.TEACHER
        teacher.profile.save()
        self.client.force_login(teacher)
        denied = self.client.post(
            reverse("admin:auth_user_password_change", args=(student.pk,)),
            {"password1": "Never-Set-This-Password", "password2": "Never-Set-This-Password"},
        )
        self.assertIn(denied.status_code, (302, 403))
        student.refresh_from_db()
        self.assertTrue(student.check_password("Surname"))

        admin = User.objects.create_superuser(
            username="reset-admin", email="reset-admin@example.test", password="admin-safe-password"
        )
        self.client.force_login(admin)
        reset_url = reverse("admin:auth_user_password_change", args=(student.pk,))
        response = self.client.post(
            reset_url,
            {"password1": "New-Admin-Password-2035!", "password2": "New-Admin-Password-2035!"},
        )
        self.assertEqual(response.status_code, 302)
        student.refresh_from_db()
        self.assertTrue(student.check_password("New-Admin-Password-2035!"))
        self.assertFalse(student.check_password("surname"))

    def test_teacher_and_administrator_passwords_remain_case_sensitive(self):
        teacher = User.objects.create_user(
            username="case-teacher", password="TeachER-Secret-45", last_name="Teacher"
        )
        teacher.profile.role = UserProfile.Role.TEACHER
        teacher.profile.surname_password_login = True
        teacher.profile.save()
        administrator = User.objects.create_user(
            username="case-admin", password="Admin-Secret-45", last_name="Admin"
        )
        administrator.profile.role = UserProfile.Role.ADMINISTRATOR
        administrator.profile.surname_password_login = True
        administrator.profile.save()

        for user, altered in ((teacher, "teacher-secret-45"), (administrator, "admin-secret-45")):
            response = self.client.post(
                reverse("accounts:login"),
                {"username": user.username, "password": altered},
            )
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("_auth_user_id", self.client.session)
