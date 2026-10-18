from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import reverse
from unittest.mock import patch
from .models import UserProfile

User = get_user_model()


class AuthenticationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="student-one",
            password="A-safe-test-password-2030!",
            first_name="Student",
            last_name="One",
        )

    def test_new_user_gets_student_profile_and_password_is_hashed(self):
        self.assertEqual(self.user.profile.role, UserProfile.Role.STUDENT)
        self.assertNotEqual(self.user.password, "A-safe-test-password-2030!")
        self.assertTrue(self.user.check_password("A-safe-test-password-2030!"))

    def test_user_can_sign_in_with_username(self):
        response = self.client.post(
            reverse("accounts:login"),
            {"username": self.user.username, "password": "A-safe-test-password-2030!"},
        )
        self.assertRedirects(response, reverse("accounts:dashboard"), fetch_redirect_response=False)
        self.assertIn("_auth_user_id", self.client.session)

    def test_student_can_sign_in_with_registration_number(self):
        self.user.profile.registration_number = " TLC2026001 "
        self.user.profile.save()
        self.assertEqual(self.user.profile.registration_number, "TLC2026001")
        response = self.client.post(
            reverse("accounts:login"),
            {"username": "TLC2026001", "password": "A-safe-test-password-2030!"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("_auth_user_id", self.client.session)

    def test_legacy_student_surname_password_remains_case_insensitive(self):
        self.user.last_name = "Bello"
        self.user.set_password("Bello")
        self.user.save()
        self.user.profile.registration_number = "TLS-2030-CASE"
        self.user.profile.surname_password_login = True
        self.user.profile.save()

        for password in ("Bello", "BELLO", "bello", "bElLo"):
            with self.subTest(password_case=password):
                self.client.logout()
                response = self.client.post(
                    reverse("accounts:login"),
                    {"username": "TLS-2030-CASE", "password": password},
                )
                self.assertEqual(response.status_code, 302)
                self.assertIn("_auth_user_id", self.client.session)

    def test_student_surname_policy_rejects_wrong_password(self):
        self.user.last_name = "Bello"
        self.user.set_password("Bello")
        self.user.save()
        self.user.profile.surname_password_login = True
        self.user.profile.save()
        response = self.client.post(
            reverse("accounts:login"),
            {"username": self.user.username, "password": "Bel1o"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_non_imported_student_password_remains_case_sensitive(self):
        self.user.last_name = "Bello"
        self.user.set_password("Bello")
        self.user.save()
        response = self.client.post(
            reverse("accounts:login"),
            {"username": self.user.username, "password": "BELLO"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_registration_numbers_are_unique_without_case_variants(self):
        self.user.profile.registration_number = "TLS-2030-001"
        self.user.profile.save()
        another_user = User.objects.create_user(username="student-two")
        another_user.profile.registration_number = "tls-2030-001"
        with self.assertRaises(ValidationError):
            another_user.profile.save()

    def test_invalid_password_does_not_authenticate(self):
        response = self.client.post(
            reverse("accounts:login"),
            {"username": self.user.username, "password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_teacher_student_and_administrator_can_log_in(self):
        teacher = User.objects.create_user(
            username="teacher-login", password="A-safe-test-password-2030!"
        )
        teacher.profile.role = UserProfile.Role.TEACHER
        teacher.profile.save()
        administrator = User.objects.create_user(
            username="administrator-login",
            password="A-safe-test-password-2030!",
            is_staff=True,
        )
        administrator.profile.role = UserProfile.Role.ADMINISTRATOR
        administrator.profile.save()

        expected_destinations = (
            (self.user, reverse("accounts:student_dashboard")),
            (teacher, reverse("accounts:teacher_dashboard")),
            (administrator, reverse("accounts:administrator_dashboard")),
        )
        for user, destination in expected_destinations:
            with self.subTest(role=user.profile.role):
                self.client.logout()
                response = self.client.post(
                    reverse("accounts:login"),
                    {"username": user.username, "password": "A-safe-test-password-2030!"},
                )
                self.assertRedirects(
                    response,
                    reverse("accounts:dashboard"),
                    fetch_redirect_response=False,
                )
                self.assertEqual(self.client.session.get("_auth_user_id"), str(user.pk))
                dashboard_response = self.client.get(reverse("accounts:dashboard"))
                self.assertRedirects(
                    dashboard_response, destination, fetch_redirect_response=False
                )

    def test_database_errors_during_authentication_are_not_reported_as_bad_credentials(self):
        with patch.object(User.objects, "filter", side_effect=OperationalError("table missing")):
            with self.assertRaisesMessage(OperationalError, "table missing"):
                self.client.post(
                    reverse("accounts:login"),
                    {"username": "unknown-account", "password": "wrong"},
                )

    def test_repeated_invalid_logins_are_rate_limited(self):
        response = None
        for _ in range(10):
            response = self.client.post(
                reverse("accounts:login"),
                {"username": self.user.username, "password": "wrong-password"},
            )
            self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Please enter a correct username and password.")
        response = self.client.post(
            reverse("accounts:login"),
            {"username": self.user.username, "password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "900")
        self.assertContains(response, "Too many sign-in attempts", status_code=429)

    def test_successful_login_clears_failure_counter(self):
        for _ in range(2):
            self.client.post(
                reverse("accounts:login"),
                {"username": self.user.username, "password": "wrong-password"},
            )
        response = self.client.post(
            reverse("accounts:login"),
            {"username": self.user.username, "password": "A-safe-test-password-2030!"},
        )
        self.assertEqual(response.status_code, 302)
        self.client.logout()
        response = self.client.post(
            reverse("accounts:login"),
            {"username": self.user.username, "password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 200)

    @patch("accounts.views.cache.get", side_effect=RuntimeError("cache unavailable"))
    def test_login_fails_safely_when_throttle_cache_is_unavailable(self, _cache_get):
        response = self.client.post(
            reverse("accounts:login"),
            {"username": self.user.username, "password": "A-safe-test-password-2030!"},
        )
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertNotContains(response, "cache unavailable", status_code=503)

    def test_login_page_shows_school_logo_and_password_visibility_control(self):
        response = self.client.get(reverse("accounts:login"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        logo_position = html.index('class="login-logo"')
        username_position = html.index('id="id_username"')
        password_position = html.index('id="id_password"')
        self.assertLess(logo_position, username_position)
        self.assertLess(logo_position, password_position)
        self.assertContains(response, 'alt="THE LEGENDS SCHOOL logo"')
        self.assertContains(response, 'aria-label="Show password"')
        self.assertContains(response, 'aria-controls="id_password"')
        self.assertContains(response, 'aria-pressed="false"')
        self.assertContains(response, 'type="button" id="toggle-password"')
        self.assertContains(response, 'id="password-hidden-icon"')
        self.assertContains(response, 'id="password-visible-icon"')
        self.assertContains(response, "hiddenIcon.hidden = willBeVisible")
        self.assertContains(response, 'passwordInput.type = willBeVisible ? "text" : "password"')

    def test_login_form_requires_csrf_token(self):
        csrf_client = Client(enforce_csrf_checks=True)
        response = csrf_client.post(
            reverse("accounts:login"),
            {"username": self.user.username, "password": "A-safe-test-password-2030!"},
        )
        self.assertEqual(response.status_code, 403)

    def test_logout_requires_post_and_ends_session(self):
        self.client.force_login(self.user)
        get_response = self.client.get(reverse("accounts:logout"))
        self.assertEqual(get_response.status_code, 405)

        post_response = self.client.post(reverse("accounts:logout"))
        self.assertRedirects(post_response, reverse("home"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        csrf_response = csrf_client.post(reverse("accounts:logout"))
        self.assertEqual(csrf_response.status_code, 403)

    def test_user_can_change_password_after_authenticating(self):
        self.user.profile.role = UserProfile.Role.TEACHER
        self.user.profile.save()
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("accounts:password_change"),
            {
                "old_password": "A-safe-test-password-2030!",
                "new_password1": "A-new-safe-password-2031!",
                "new_password2": "A-new-safe-password-2031!",
            },
        )
        self.assertRedirects(
            response,
            reverse("accounts:password_change_done"),
            fetch_redirect_response=False,
        )
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("A-new-safe-password-2031!"))

    def test_student_cannot_change_own_password(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("accounts:password_change"))
        self.assertEqual(response.status_code, 403)
        response = self.client.post(
            reverse("accounts:password_change"),
            {
                "old_password": "A-safe-test-password-2030!",
                "new_password1": "A-new-safe-password-2031!",
                "new_password2": "A-new-safe-password-2031!",
            },
        )
        self.assertEqual(response.status_code, 403)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("A-safe-test-password-2030!"))


class RoleAccessTests(TestCase):
    def setUp(self):
        self.student = User.objects.create_user(username="student", password="long-password-123")
        self.teacher = User.objects.create_user(username="teacher", password="long-password-123")
        self.administrator = User.objects.create_user(
            username="administrator", password="long-password-123"
        )
        self.teacher.profile.role = UserProfile.Role.TEACHER
        self.teacher.profile.save()
        self.administrator.profile.role = UserProfile.Role.ADMINISTRATOR
        self.administrator.profile.save()

    def test_anonymous_user_is_sent_to_sign_in(self):
        response = self.client.get(reverse("accounts:student_dashboard"))
        self.assertRedirects(
            response,
            f"{reverse('accounts:login')}?next={reverse('accounts:student_dashboard')}",
            fetch_redirect_response=False,
        )

    def test_each_role_can_only_open_its_own_dashboard(self):
        dashboards = (
            (self.student, "accounts:student_dashboard", "accounts:teacher_dashboard"),
            (self.teacher, "accounts:teacher_dashboard", "accounts:student_dashboard"),
            (
                self.administrator,
                "accounts:administrator_dashboard",
                "accounts:teacher_dashboard",
            ),
        )
        for user, allowed_name, denied_name in dashboards:
            with self.subTest(role=user.profile.role):
                self.client.force_login(user)
                allowed = self.client.get(reverse(allowed_name))
                denied = self.client.get(reverse(denied_name))
                self.assertEqual(allowed.status_code, 200)
                self.assertEqual(denied.status_code, 403)
                self.client.logout()

    def test_dashboard_dispatches_by_role(self):
        self.client.force_login(self.teacher)
        response = self.client.get(reverse("accounts:dashboard"))
        self.assertRedirects(
            response,
            reverse("accounts:teacher_dashboard"),
            fetch_redirect_response=False,
        )

    def test_database_rejects_unknown_profile_roles(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                UserProfile.objects.filter(user=self.student).update(role="root")

    def test_teacher_with_django_user_permissions_cannot_assign_roles(self):
        staff_teacher = User.objects.create_user(
            username="staff-teacher", is_staff=True, password="long-password-123"
        )
        staff_teacher.profile.role = UserProfile.Role.TEACHER
        staff_teacher.profile.save()
        user_permissions = Permission.objects.filter(
            content_type__app_label="auth",
            codename__in=("view_user", "add_user", "change_user", "delete_user"),
        )
        staff_teacher.user_permissions.add(*user_permissions)
        self.client.force_login(staff_teacher)

        response = self.client.get(reverse("admin:auth_user_changelist"))
        self.assertEqual(response.status_code, 403)

    def test_staff_registration_number_is_rejected(self):
        self.teacher.profile.registration_number = "STAFF-001"
        with self.assertRaises(ValidationError):
            self.teacher.profile.save()


class StudentPasswordResetAccessTests(TestCase):
    def setUp(self):
        self.student = User.objects.create_user(
            username="reset-student",
            password="original-test-password",
            first_name="Test",
            last_name="Student",
        )
        self.student.profile.registration_number = "TEST-RESET-001"
        self.student.profile.save()
        self.teacher = User.objects.create_user(
            username="reset-teacher", password="teacher-test-password", is_staff=True
        )
        self.teacher.profile.role = UserProfile.Role.TEACHER
        self.teacher.profile.save()
        change_user = Permission.objects.get(
            content_type__app_label="auth", codename="change_user"
        )
        self.teacher.user_permissions.add(change_user)
        self.administrator = User.objects.create_user(
            username="reset-administrator",
            password="administrator-test-password",
            is_staff=True,
        )
        self.administrator.profile.role = UserProfile.Role.ADMINISTRATOR
        self.administrator.profile.save()
        self.administrator.user_permissions.add(change_user)
        self.password_url = reverse(
            "admin:auth_user_password_change", args=(self.student.pk,)
        )

    def test_teacher_cannot_open_student_password_reset(self):
        self.client.force_login(self.teacher)
        response = self.client.get(self.password_url)
        self.assertEqual(response.status_code, 403)
        self.student.refresh_from_db()
        self.assertTrue(self.student.check_password("original-test-password"))

    def test_authorized_administrator_can_reset_student_password_in_admin(self):
        self.client.force_login(self.administrator)
        response = self.client.get(self.password_url)
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            self.password_url,
            {"password1": "administrator-reset-test-password", "password2": "administrator-reset-test-password"},
        )
        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertTrue(self.student.check_password("administrator-reset-test-password"))
