from datetime import timedelta
from http.server import SimpleHTTPRequestHandler
import os
from pathlib import Path
import shutil
import socketserver
import subprocess
import tempfile
from threading import Thread
from unittest import skipUnless
from unittest.mock import patch
import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import UserProfile
from academics.models import (
    AcademicSession,
    AcademicTerm,
    ClassArm,
    ClassLevel,
    StudentEnrollment,
    Subject,
    TeacherAssignment,
)
from .models import Exam, ExamAttempt, Question, StudentAnswer

User = get_user_model()


def run_chromium_page(html, virtual_time_ms):
    with tempfile.TemporaryDirectory() as temporary_directory:
        (Path(temporary_directory) / "page.html").write_text(html)

        class QuietHandler(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=temporary_directory, **kwargs)

            def log_message(self, *_args):
                pass

        with socketserver.TCPServer(("127.0.0.1", 0), QuietHandler) as server:
            server_thread = Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            url = f"http://127.0.0.1:{server.server_address[1]}/page.html"
            try:
                result = subprocess.run(
                    [
                        shutil.which("chromium"), "--headless", "--no-sandbox",
                        "--disable-gpu", "--disable-dev-shm-usage",
                        f"--virtual-time-budget={virtual_time_ms}", "--dump-dom", url,
                    ],
                    check=True, capture_output=True, text=True, timeout=40,
                )
            finally:
                server.shutdown()
                server_thread.join(timeout=2)
    return result.stdout


class ExamSetupMixin:
    def setUp(self):
        self.session = AcademicSession.objects.create(
            name="2030/2031", start_date="2030-09-01", end_date="2031-07-31"
        )
        self.term = AcademicTerm.objects.create(
            session=self.session, number=AcademicTerm.Number.FIRST,
            start_date="2030-09-01", end_date="2030-12-20",
        )
        level = ClassLevel.objects.get(code=ClassLevel.Code.JSS1)
        self.arm = ClassArm.objects.create(level=level, name="A")
        self.subject = Subject.objects.create(code="MAT", name="Mathematics")
        self.teacher = self.make_user("teacher", UserProfile.Role.TEACHER, is_staff=True)
        self.other_teacher = self.make_user("other-teacher", UserProfile.Role.TEACHER, is_staff=True)
        self.admin = self.make_user("admin", UserProfile.Role.ADMINISTRATOR, is_staff=True)
        self.student = self.make_user("student", UserProfile.Role.STUDENT)
        self.assignment = TeacherAssignment.objects.create(
            teacher=self.teacher.profile, subject=self.subject, class_arm=self.arm, term=self.term
        )
        self.other_assignment = TeacherAssignment.objects.create(
            teacher=self.other_teacher.profile,
            subject=Subject.objects.create(code="SCI", name="Science"),
            class_arm=ClassArm.objects.create(level=level, name="B"), term=self.term,
        )

    @staticmethod
    def make_user(username, role, is_staff=False):
        user = User.objects.create_user(
            username=username, password="a-long-test-password", is_staff=is_staff
        )
        user.profile.role = role
        user.profile.save()
        return user

    def make_exam(self, *, assignment=None, creator=None, **overrides):
        now = timezone.now()
        values = {
            "title": "Algebra Test", "instructions": "Choose one answer for each question.",
            "assignment": assignment or self.assignment,
            "created_by": (creator or self.teacher).profile,
            "opens_at": now + timedelta(days=2),
            "closes_at": now + timedelta(days=2, hours=2),
            "duration_minutes": 90, "pass_mark": 5,
        }
        values.update(overrides)
        return Exam.objects.create(**values)

    @staticmethod
    def add_question(exam, **overrides):
        values = {
            "order": 1, "question_text": "What is 2 + 2?", "option_a": "3",
            "option_b": "4", "option_c": "5", "option_d": "6",
            "correct_option": Question.Option.B, "marks": 5,
        }
        values.update(overrides)
        return Question.objects.create(exam=exam, **values)


class ExamModelTests(ExamSetupMixin, TestCase):
    def test_exam_uses_authorized_class_subject_and_term_assignment(self):
        exam = self.make_exam()
        self.assertEqual(exam.class_arm.code, "JSS1A")
        self.assertEqual(exam.subject, self.subject)
        self.assertEqual(exam.term, self.term)

    def test_schedule_must_be_ordered_and_duration_fit_availability(self):
        now = timezone.now()
        with self.assertRaises(ValidationError):
            self.make_exam(opens_at=now + timedelta(hours=2), closes_at=now)
        with self.assertRaises(ValidationError):
            self.make_exam(opens_at=now, closes_at=now + timedelta(minutes=30), duration_minutes=60)

    def test_duration_and_pass_mark_are_validated(self):
        with self.assertRaises(ValidationError):
            self.make_exam(duration_minutes=481)
        with self.assertRaises(ValidationError):
            self.make_exam(pass_mark=-1)

    def test_question_requires_four_distinct_options_and_valid_marks(self):
        exam = self.make_exam()
        invalid_values = (
            {"option_d": ""}, {"option_c": "  3  "}, {"marks": 0}, {"marks": 101},
        )
        for invalid in invalid_values:
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                self.add_question(exam, **invalid)
        question = self.add_question(exam, option_a="  one   ", option_b="two")
        self.assertEqual(question.option_a, "one")

    def test_publishing_requires_question_and_pass_mark_within_total(self):
        exam = self.make_exam()
        with self.assertRaises(ValidationError):
            exam.publish()
        exam.refresh_from_db()
        self.assertEqual(exam.status, Exam.Status.DRAFT)
        self.add_question(exam)
        exam.pass_mark = 6
        exam.save()
        with self.assertRaises(ValidationError):
            exam.publish()
        exam.refresh_from_db()
        self.assertEqual(exam.status, Exam.Status.DRAFT)
        exam.pass_mark = 5
        exam.save()
        exam.publish()
        exam.refresh_from_db()
        self.assertEqual(exam.status, Exam.Status.PUBLISHED)
        self.assertIsNotNone(exam.published_at)

    def test_close_sets_timestamp_and_published_content_is_frozen(self):
        exam = self.make_exam()
        question = self.add_question(exam)
        exam.publish()
        question.question_text = "Changed"
        with self.assertRaises(ValidationError):
            question.save()
        with self.assertRaises(ValidationError):
            question.delete()
        exam.title = "Changed"
        with self.assertRaises(ValidationError):
            exam.save()
        exam.refresh_from_db()
        exam.close()
        exam.refresh_from_db()
        self.assertEqual(exam.status, Exam.Status.CLOSED)
        self.assertIsNotNone(exam.closed_at)

    def test_transition_rules_reject_invalid_republish_or_close(self):
        exam = self.make_exam()
        with self.assertRaises(ValidationError):
            exam.close()
        self.add_question(exam)
        exam.publish()
        with self.assertRaises(ValidationError):
            exam.publish()

    def test_teacher_assignment_owner_is_checked_on_creation(self):
        with self.assertRaises(ValidationError):
            self.make_exam(assignment=self.other_assignment)

    def test_object_permissions_are_scoped_to_assignment_owner(self):
        exam = self.make_exam()
        self.assertTrue(exam.can_be_managed_by(self.teacher))
        self.assertFalse(exam.can_be_managed_by(self.other_teacher))
        self.assertFalse(exam.can_be_managed_by(self.student))
        self.assertTrue(exam.can_be_managed_by(self.admin))


class ExamAdminAccessTests(ExamSetupMixin, TestCase):
    def grant_exam_permissions(self, user, *codenames):
        permissions = Permission.objects.filter(content_type__app_label="exams", codename__in=codenames)
        user.user_permissions.add(*permissions)

    def test_teacher_sees_only_their_exams_and_cannot_open_another_change_page(self):
        own_exam = self.make_exam()
        other_exam = self.make_exam(
            assignment=self.other_assignment, creator=self.other_teacher, title="Other exam"
        )
        self.grant_exam_permissions(self.teacher, "view_exam", "change_exam", "add_exam")
        self.client.force_login(self.teacher)
        listing = self.client.get(reverse("admin:exams_exam_changelist"))
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, own_exam.title)
        self.assertNotContains(listing, other_exam.title)
        denied = self.client.get(reverse("admin:exams_exam_change", args=(other_exam.pk,)))
        self.assertEqual(denied.status_code, 302)
        self.assertRedirects(denied, reverse("admin:index"))
        admin_home = self.client.get(reverse("admin:index"))
        self.assertNotContains(admin_home, other_exam.title)

    def test_teacher_add_form_only_offers_their_assignments(self):
        self.grant_exam_permissions(self.teacher, "view_exam", "add_exam")
        self.client.force_login(self.teacher)
        response = self.client.get(reverse("admin:exams_exam_add"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(self.assignment))
        self.assertNotContains(response, str(self.other_assignment))


class TeacherExamWebsiteTests(ExamSetupMixin, TestCase):
    def grant_exam_permissions(self, user, *codenames):
        permissions = Permission.objects.filter(content_type__app_label="exams", codename__in=codenames)
        user.user_permissions.add(*permissions)

    def exam_post_data(self, *, status="draft", assignment=None, question=True):
        opens = timezone.localtime(timezone.now() + timedelta(days=2)).replace(second=0, microsecond=0)
        closes = opens + timedelta(hours=2)
        data = {
            "title": "Website exam",
            "instructions": "Choose the best answer.",
            "assignment": str((assignment or self.assignment).pk),
            "opens_at": opens.strftime("%Y-%m-%dT%H:%M"),
            "closes_at": closes.strftime("%Y-%m-%dT%H:%M"),
            "duration_minutes": "60",
            "pass_mark": "5",
            "status": status,
            "questions-TOTAL_FORMS": "1",
            "questions-INITIAL_FORMS": "0",
            "questions-MIN_NUM_FORMS": "0",
            "questions-MAX_NUM_FORMS": "1000",
        }
        if question:
            data.update({
                "questions-0-order": "1",
                "questions-0-bank_question": "",
                "questions-0-question_text": "What is 2 + 2?",
                "questions-0-option_a": "3",
                "questions-0-option_b": "4",
                "questions-0-option_c": "5",
                "questions-0-option_d": "6",
                "questions-0-correct_option": "B",
                "questions-0-marks": "5",
            })
        return data

    def test_teacher_dashboard_links_to_my_exams_and_create_exam(self):
        self.client.force_login(self.teacher)
        response = self.client.get(reverse("accounts:teacher_dashboard"))
        self.assertContains(response, reverse("exams:teacher_exams"))
        self.assertContains(response, reverse("exams:teacher_exam_create"))

    def test_teacher_exam_list_and_assignment_choices_are_scoped(self):
        own_exam = self.make_exam()
        other_exam = self.make_exam(
            assignment=self.other_assignment, creator=self.other_teacher, title="Other teacher exam"
        )
        self.client.force_login(self.teacher)
        listing = self.client.get(reverse("exams:teacher_exams"))
        self.assertContains(listing, own_exam.title)
        self.assertNotContains(listing, other_exam.title)
        create = self.client.get(reverse("exams:teacher_exam_create"))
        self.assertContains(create, str(self.assignment))
        self.assertNotContains(create, str(self.other_assignment))

    def test_only_teacher_role_can_use_website_exam_management(self):
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse("exams:teacher_exams")).status_code, 403)
        self.client.force_login(self.other_teacher)
        self.assertEqual(self.client.get(reverse("exams:teacher_exam_create")).status_code, 200)

    def test_teacher_can_create_draft_with_question(self):
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse("exams:teacher_exam_create"), self.exam_post_data()
        )
        self.assertRedirects(response, reverse("exams:teacher_exams"))
        exam = Exam.objects.get(title="Website exam")
        self.assertEqual(exam.status, Exam.Status.DRAFT)
        self.assertEqual(exam.created_by, self.teacher.profile)
        self.assertEqual(exam.assignment, self.assignment)
        self.assertEqual(exam.questions.count(), 1)

    def test_create_saves_three_populated_rows_and_ignores_one_blank_row(self):
        data = self.exam_post_data(status=Exam.Status.PUBLISHED)
        data.update({
            "pass_mark": "12",
            "questions-TOTAL_FORMS": "4",
        })
        for index, (text, a, b, c, d, correct) in enumerate((
            ("First question?", "A1", "B1", "C1", "D1", "A"),
            ("Second question?", "A2", "B2", "C2", "D2", "B"),
            ("Third question?", "A3", "B3", "C3", "D3", "C"),
        )):
            prefix = f"questions-{index}-"
            data.update({
                prefix + "order": str(index + 1),
                prefix + "bank_question": "",
                prefix + "question_text": text,
                prefix + "option_a": a,
                prefix + "option_b": b,
                prefix + "option_c": c,
                prefix + "option_d": d,
                prefix + "correct_option": correct,
                prefix + "marks": "4",
            })
        # questions-3 is an untouched blank extra form, as on the rendered page.
        self.client.force_login(self.teacher)
        response = self.client.post(reverse("exams:teacher_exam_create"), data)
        self.assertRedirects(response, reverse("exams:teacher_exams"))
        exam = Exam.objects.get(title="Website exam")
        self.assertEqual(exam.status, Exam.Status.PUBLISHED)
        self.assertEqual(exam.questions.count(), 3)
        self.assertEqual(list(exam.questions.order_by("order").values_list("order", flat=True)), [1, 2, 3])

    def test_invalid_question_does_not_create_exam(self):
        self.client.force_login(self.teacher)
        data = self.exam_post_data()
        data["questions-0-option_d"] = ""
        response = self.client.post(reverse("exams:teacher_exam_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Exam.objects.filter(title="Website exam").count(), 0)
        self.assertContains(response, "This field is required")

    def test_teacher_can_edit_owned_draft(self):
        exam = self.make_exam()
        question = self.add_question(exam)
        data = self.exam_post_data()
        data["title"] = "Updated draft title"
        data["questions-INITIAL_FORMS"] = "1"
        data["questions-0-id"] = str(question.pk)
        data["questions-0-exam"] = str(exam.pk)
        self.client.force_login(self.teacher)
        response = self.client.post(reverse("exams:teacher_exam_edit", args=(exam.pk,)), data)
        self.assertRedirects(response, reverse("exams:teacher_exams"))
        exam.refresh_from_db()
        self.assertEqual(exam.title, "Updated draft title")
        self.assertEqual(exam.questions.count(), 1)

    def test_teacher_can_publish_valid_exam_and_cannot_publish_without_questions(self):
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse("exams:teacher_exam_create"),
            self.exam_post_data(status=Exam.Status.PUBLISHED),
        )
        self.assertRedirects(response, reverse("exams:teacher_exams"))
        exam = Exam.objects.get(title="Website exam")
        self.assertEqual(exam.status, Exam.Status.PUBLISHED)
        self.assertIsNotNone(exam.published_at)

        data = self.exam_post_data(status=Exam.Status.PUBLISHED, question=False)
        data["title"] = "Empty exam"
        response = self.client.post(reverse("exams:teacher_exam_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Exam.objects.filter(title="Empty exam").exists())
        self.assertContains(response, "Add at least one valid question")

    def test_assignment_must_belong_to_teacher(self):
        self.client.force_login(self.teacher)
        data = self.exam_post_data(assignment=self.other_assignment)
        response = self.client.post(reverse("exams:teacher_exam_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Exam.objects.filter(title="Website exam").exists())

    def test_teacher_cannot_edit_another_teachers_exam(self):
        other_exam = self.make_exam(
            assignment=self.other_assignment, creator=self.other_teacher, title="Private draft"
        )
        self.client.force_login(self.teacher)
        response = self.client.get(reverse("exams:teacher_exam_edit", args=(other_exam.pk,)))
        self.assertEqual(response.status_code, 404)
        response = self.client.post(
            reverse("exams:teacher_exam_edit", args=(other_exam.pk,)),
            self.exam_post_data(),
        )
        self.assertEqual(response.status_code, 404)
        other_exam.refresh_from_db()
        self.assertEqual(other_exam.title, "Private draft")

    def test_student_and_nonstaff_teacher_are_denied_exam_admin(self):
        self.client.force_login(self.student)
        student_response = self.client.get(reverse("admin:exams_exam_changelist"))
        self.assertEqual(student_response.status_code, 302)
        self.assertIn(reverse("admin:login"), student_response["Location"])
        nonstaff = self.make_user("nonstaff-teacher", UserProfile.Role.TEACHER)
        self.client.force_login(nonstaff)
        nonstaff_response = self.client.get(reverse("admin:exams_exam_changelist"))
        self.assertEqual(nonstaff_response.status_code, 302)
        self.assertIn(reverse("admin:login"), nonstaff_response["Location"])

    def test_administrator_can_view_exam_list(self):
        self.make_exam()
        self.grant_exam_permissions(self.admin, "view_exam", "add_exam", "change_exam")
        self.client.force_login(self.admin)
        response = self.client.get(reverse("admin:exams_exam_changelist"))
        self.assertEqual(response.status_code, 200)


class StudentExamWorkflowTests(ExamSetupMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.enrollment = StudentEnrollment.objects.create(
            student=self.student.profile, class_arm=self.arm, term=self.term
        )
        now = timezone.now()
        self.exam = self.make_exam(
            opens_at=now - timedelta(minutes=10),
            closes_at=now + timedelta(hours=2),
            duration_minutes=60,
            pass_mark=0,
        )
        self.question = self.add_question(self.exam)
        self.second_question = self.add_question(
            self.exam,
            order=2,
            question_text="What is 3 + 3?",
            option_a="5",
            option_b="6",
            option_c="7",
            option_d="8",
            correct_option=Question.Option.B,
        )
        self.exam.publish()
        self.client.force_login(self.student)

    def start(self):
        response = self.client.post(reverse("exams:start_attempt", args=(self.exam.pk,)))
        self.assertEqual(response.status_code, 302)
        return ExamAttempt.objects.get(exam=self.exam, student=self.student.profile)

    def test_dashboard_lists_only_open_published_exams_for_active_enrollment(self):
        response = self.client.get(reverse("accounts:student_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.exam.title)

        future = self.make_exam(
            title="Future exam", opens_at=timezone.now() + timedelta(days=1),
            closes_at=timezone.now() + timedelta(days=1, hours=2), pass_mark=0,
        )
        self.add_question(future)
        future.publish()
        upcoming_response = self.client.get(reverse("accounts:student_dashboard"))
        self.assertContains(upcoming_response, future.title)
        self.assertContains(upcoming_response, "Upcoming examinations")
        self.assertFalse(
            ExamAttempt.objects.filter(exam=future, student=self.student.profile).exists()
        )

        other_student = self.make_user("unenrolled", UserProfile.Role.STUDENT)
        self.client.force_login(other_student)
        response = self.client.get(reverse("accounts:student_dashboard"))
        self.assertNotContains(response, self.exam.title)

    def test_instruction_page_checks_student_role_enrollment_and_publication(self):
        response = self.client.get(reverse("exams:instructions", args=(self.exam.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.exam.instructions)
        self.client.force_login(self.other_teacher)
        self.assertEqual(
            self.client.get(reverse("exams:instructions", args=(self.exam.pk,))).status_code,
            403,
        )
        self.client.force_login(self.make_user("not-enrolled", UserProfile.Role.STUDENT))
        self.assertEqual(
            self.client.get(reverse("exams:instructions", args=(self.exam.pk,))).status_code,
            403,
        )

    def test_start_creates_one_attempt_and_repeated_start_resumes_it(self):
        attempt = self.start()
        first_id = attempt.pk
        original_order = list(attempt.question_order)
        self.assertEqual(set(original_order), {self.question.pk, self.second_question.pk})
        self.assertEqual(attempt.status, ExamAttempt.Status.IN_PROGRESS)
        self.assertLessEqual(
            attempt.deadline_at,
            attempt.started_at + timedelta(minutes=self.exam.duration_minutes),
        )
        self.client.post(reverse("exams:start_attempt", args=(self.exam.pk,)))
        self.assertEqual(
            ExamAttempt.objects.filter(exam=self.exam, student=self.student.profile).count(), 1
        )
        self.assertEqual(
            self.client.session.get("_auth_user_id"), str(self.student.pk)
        )
        self.assertTrue(ExamAttempt.objects.filter(pk=first_id).exists())
        attempt.refresh_from_db()
        self.assertEqual(attempt.question_order, original_order)

    def test_question_order_is_independent_per_attempt_and_stable_on_resume(self):
        calls = 0

        def controlled_shuffle(question_ids):
            nonlocal calls
            calls += 1
            if calls == 1:
                question_ids.reverse()

        with patch("exams.views.random.shuffle", side_effect=controlled_shuffle):
            first_attempt = self.start()
            first_order = list(first_attempt.question_order)
            first_page = self.client.get(reverse("exams:attempt", args=(first_attempt.pk,)))
            self.assertEqual(
                [row["question"].pk for row in first_page.context["question_rows"]],
                first_order,
            )
            resumed_page = self.client.get(reverse("exams:attempt", args=(first_attempt.pk,)))
            self.assertEqual(
                [row["question"].pk for row in resumed_page.context["question_rows"]],
                first_order,
            )

            another_student = self.make_user("student-two", UserProfile.Role.STUDENT)
            StudentEnrollment.objects.create(
                student=another_student.profile, class_arm=self.arm, term=self.term
            )
            self.client.force_login(another_student)
            response = self.client.post(reverse("exams:start_attempt", args=(self.exam.pk,)))
            self.assertEqual(response.status_code, 302)
            second_attempt = ExamAttempt.objects.get(exam=self.exam, student=another_student.profile)
            self.assertNotEqual(first_order, second_attempt.question_order)
            self.assertEqual(set(second_attempt.question_order), set(first_order))

    def test_shuffled_answers_are_graded_by_question_id(self):
        attempt = self.start()
        attempt.question_order = [self.second_question.pk, self.question.pk]
        attempt.save(update_fields=("question_order",))
        StudentAnswer.objects.create(
            attempt=attempt, question=self.question, selected_option=self.question.correct_option
        )
        StudentAnswer.objects.create(
            attempt=attempt,
            question=self.second_question,
            selected_option=self.second_question.correct_option,
        )
        attempt.finalize(at=timezone.now())
        from results.services import grade_attempt

        result, created = grade_attempt(attempt)
        self.assertTrue(created)
        self.assertEqual(result.correct_answers, 2)
        self.assertEqual(result.incorrect_answers, 0)
        self.assertEqual(result.unanswered_questions, 0)
        self.assertEqual(result.marks_awarded, result.total_marks)

    def test_start_is_rejected_for_draft_scheduled_or_ineligible_exam(self):
        opens_at = timezone.now() + timedelta(hours=1)
        future = self.make_exam(
            title="Not open", opens_at=opens_at,
            closes_at=opens_at + timedelta(hours=2), pass_mark=0,
        )
        self.add_question(future)
        future.publish()
        response = self.client.post(reverse("exams:start_attempt", args=(future.pk,)))
        self.assertEqual(response.status_code, 403)
        self.assertFalse(ExamAttempt.objects.filter(exam=future).exists())

        draft = self.make_exam(title="Draft exam", pass_mark=0)
        self.assertEqual(
            self.client.post(reverse("exams:start_attempt", args=(draft.pk,))).status_code,
            403,
        )

    def test_answers_are_saved_restored_and_correct_answers_are_not_rendered(self):
        attempt = self.start()
        answer_url = reverse(
            "exams:save_answer", args=(attempt.pk, self.question.pk)
        )
        response = self.client.post(answer_url, {"selected_option": "C"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            StudentAnswer.objects.get(attempt=attempt, question=self.question).selected_option,
            "C",
        )
        page = self.client.get(reverse("exams:attempt", args=(attempt.pk,)))
        self.assertContains(page, 'value="C" checked')
        self.assertNotContains(page, "correct_option")
        self.assertEqual(
            self.client.post(answer_url, {"selected_option": "Z"}).status_code, 400
        )

    def test_ajax_answer_save_returns_a_matching_json_confirmation(self):
        attempt = self.start()
        answer_url = reverse("exams:save_answer", args=(attempt.pk, self.question.pk))

        response = self.client.post(
            answer_url,
            {"selected_option": "C"},
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        receipt = response.json()
        self.assertEqual(receipt["saved"], True)
        self.assertEqual(receipt["question_id"], self.question.pk)
        self.assertEqual(receipt["selected_option"], "C")
        self.assertEqual(receipt["answer_version"], 1)
        self.assertTrue(uuid.UUID(receipt["save_token"]))
        self.assertEqual(
            StudentAnswer.objects.get(attempt=attempt, question=self.question).selected_option,
            "C",
        )

    def test_unauthenticated_ajax_answer_save_returns_authentication_status(self):
        attempt = self.start()
        answer_url = reverse("exams:save_answer", args=(attempt.pk, self.question.pk))
        self.client.logout()

        response = self.client.post(
            answer_url,
            {"selected_option": "C"},
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"error": "authentication_required"})
        form_response = self.client.post(answer_url, {"selected_option": "C"})
        self.assertEqual(form_response.status_code, 302)
        self.assertIn(reverse("accounts:login"), form_response["Location"])

    def test_attempt_page_renders_versioned_save_and_submission_status_controls(self):
        attempt = self.start()
        response = self.client.get(reverse("exams:attempt", args=(attempt.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="answer_version" value="0"')
        self.assertContains(response, 'name="save_token" value=""')
        self.assertContains(response, 'id="save-summary"')
        self.assertContains(response, "controller.abort()")
        self.assertContains(response, "payload.save_token === record.token")
        self.assertContains(response, "values[form.dataset.question].token === record.token")
        self.assertContains(response, "submission is paused until saves finish")
        self.assertContains(
            response,
            "Time is up. The server is checking and finalizing your attempt. Answers not confirmed as saved before the deadline may be lost. Keep this page open while submission is processed.",
        )

    def test_answer_save_retries_are_idempotent_and_return_the_same_version(self):
        attempt = self.start()
        url = reverse("exams:save_answer", args=(attempt.pk, self.question.pk))
        token = str(uuid.uuid4())
        data = {"selected_option": "C", "answer_version": "0", "save_token": token}

        first = self.client.post(url, data, HTTP_ACCEPT="application/json")
        retry = self.client.post(url, data, HTTP_ACCEPT="application/json")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(first.json(), retry.json())
        self.assertEqual(first.json()["answer_version"], 1)
        answer = StudentAnswer.objects.get(attempt=attempt, question=self.question)
        self.assertEqual(answer.answer_version, 1)
        self.assertEqual(answer.selected_option, "C")

    def test_stale_answer_version_cannot_overwrite_a_newer_accepted_answer(self):
        attempt = self.start()
        url = reverse("exams:save_answer", args=(attempt.pk, self.question.pk))
        first_token, newer_token, stale_token = (str(uuid.uuid4()) for _ in range(3))

        first = self.client.post(
            url,
            {"selected_option": "A", "answer_version": "0", "save_token": first_token},
            HTTP_ACCEPT="application/json",
        )
        newer = self.client.post(
            url,
            {"selected_option": "D", "answer_version": "1", "save_token": newer_token},
            HTTP_ACCEPT="application/json",
        )
        stale = self.client.post(
            url,
            {"selected_option": "B", "answer_version": "0", "save_token": stale_token},
            HTTP_ACCEPT="application/json",
        )
        replayed_old = self.client.post(
            url,
            {"selected_option": "A", "answer_version": "0", "save_token": first_token},
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(newer.status_code, 200)
        self.assertEqual(newer.json()["answer_version"], 2)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json(), {"error": "answer_version_conflict", "current_version": 2})
        self.assertEqual(replayed_old.status_code, 409)
        answer = StudentAnswer.objects.get(attempt=attempt, question=self.question)
        self.assertEqual(answer.selected_option, "D")
        self.assertEqual(answer.answer_version, 2)

    def test_invalid_answer_version_and_token_are_rejected(self):
        attempt = self.start()
        url = reverse("exams:save_answer", args=(attempt.pk, self.question.pk))
        for data in (
            {"selected_option": "A", "answer_version": "bad", "save_token": str(uuid.uuid4())},
            {"selected_option": "A", "answer_version": "0", "save_token": "bad-token"},
        ):
            response = self.client.post(url, data, HTTP_ACCEPT="application/json")
            self.assertEqual(response.status_code, 400)
        self.assertFalse(StudentAnswer.objects.filter(attempt=attempt, question=self.question).exists())

    def test_question_review_flags_and_answered_state_are_persisted(self):
        attempt = self.start()
        review_url = reverse(
            "exams:mark_question_for_review", args=(attempt.pk, self.second_question.pk)
        )
        self.assertEqual(self.client.post(review_url, {"marked": "true"}).status_code, 302)
        state = StudentAnswer.objects.get(attempt=attempt, question=self.second_question)
        self.assertIsNone(state.selected_option)
        self.assertTrue(state.is_marked_for_review)
        self.assertEqual(self.client.post(review_url, {"marked": "false"}).status_code, 302)
        self.assertFalse(StudentAnswer.objects.filter(pk=state.pk).exists())

    def test_json_review_flag_toggles_without_changing_saved_answers(self):
        attempt = self.start()
        self.client.post(
            reverse("exams:save_answer", args=(attempt.pk, self.question.pk)),
            {"selected_option": "C"},
        )
        review_url = reverse(
            "exams:mark_question_for_review", args=(attempt.pk, self.question.pk)
        )
        flagged = self.client.post(
            review_url, {"marked": "true"}, HTTP_ACCEPT="application/json"
        )
        self.assertEqual(flagged.status_code, 200)
        self.assertEqual(
            flagged.json(),
            {
                "ok": True,
                "question_id": self.question.pk,
                "marked_for_review": True,
                "selected_option": "C",
            },
        )
        self.assertNotIn("correct_option", flagged.json())
        answer = StudentAnswer.objects.get(attempt=attempt, question=self.question)
        self.assertEqual(answer.selected_option, "C")
        self.assertTrue(answer.is_marked_for_review)

        cleared = self.client.post(
            review_url, {"marked": "false"}, HTTP_ACCEPT="application/json"
        )
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(cleared.json()["marked_for_review"], False)
        self.assertEqual(cleared.json()["selected_option"], "C")
        answer.refresh_from_db()
        self.assertEqual(answer.selected_option, "C")
        self.assertFalse(answer.is_marked_for_review)

    def test_attempt_page_has_question_navigation_and_status_labels(self):
        attempt = self.start()
        self.client.post(
            reverse("exams:save_answer", args=(attempt.pk, self.question.pk)),
            {"selected_option": "A"},
        )
        self.client.post(
            reverse(
                "exams:mark_question_for_review",
                args=(attempt.pk, self.second_question.pk),
            ),
            {"marked": "true"},
        )
        page = self.client.get(reverse("exams:attempt", args=(attempt.pk,)))
        self.assertContains(page, 'id="prev-question"')
        self.assertContains(page, 'id="next-question"')
        self.assertContains(page, 'data-question-index="0"')
        self.assertContains(page, 'data-question-index="1"')
        self.assertContains(page, "Question 1 of 2")
        self.assertContains(page, "Grey: unanswered")
        self.assertContains(page, 'aria-label="Question 1, answered"')
        self.assertContains(
            page, 'aria-label="Question 2, unanswered, marked for review"'
        )
        self.assertContains(page, 'data-state="saved"')
        self.assertContains(page, "Saved on the server.")
        self.assertNotContains(page, "correct_option")

    def test_attempt_cannot_be_opened_or_changed_by_another_student(self):
        attempt = self.start()
        other_student = self.make_user("second-student", UserProfile.Role.STUDENT)
        self.client.force_login(other_student)
        self.assertEqual(
            self.client.get(reverse("exams:attempt", args=(attempt.pk,))).status_code, 404
        )
        self.assertEqual(
            self.client.post(
                reverse("exams:save_answer", args=(attempt.pk, self.question.pk)),
                {"selected_option": "A"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse(
                    "exams:mark_question_for_review",
                    args=(attempt.pk, self.question.pk),
                ),
                {"marked": "true"},
                HTTP_ACCEPT="application/json",
            ).status_code,
            404,
        )

    def test_attempt_deadline_is_enforced_by_server(self):
        attempt = self.start()
        timeout_url = reverse("exams:timeout_attempt", args=(attempt.pk,))
        self.assertEqual(self.client.post(timeout_url).status_code, 409)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, ExamAttempt.Status.IN_PROGRESS)

        now = timezone.now()
        expired_exam = self.make_exam(
            title="Short exam",
            opens_at=now - timedelta(hours=1),
            closes_at=now + timedelta(hours=1),
            duration_minutes=1,
            pass_mark=0,
        )
        expired_question = self.add_question(
            expired_exam,
            order=1,
            question_text="Short question?",
            option_a="one",
            option_b="two",
            option_c="three",
            option_d="four",
        )
        expired_exam.publish()
        started_at = now - timedelta(minutes=2)
        expired_attempt = ExamAttempt.objects.create(
            exam=expired_exam,
            student=self.student.profile,
            started_at=started_at,
            deadline_at=started_at + timedelta(minutes=1),
        )
        answer_url = reverse(
            "exams:save_answer", args=(expired_attempt.pk, expired_question.pk)
        )
        response = self.client.post(
            answer_url,
            {"selected_option": "A", "answer_version": "0", "save_token": str(uuid.uuid4())},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 410)
        self.assertEqual(response.json(), {"error": "attempt_expired"})
        expired_attempt.refresh_from_db()
        self.assertEqual(expired_attempt.status, ExamAttempt.Status.EXPIRED)
        self.assertFalse(StudentAnswer.objects.filter(attempt=expired_attempt).exists())

    def test_marking_for_review_after_deadline_finalizes_and_grades(self):
        from results.models import Result

        now = timezone.now()
        expired_exam = self.make_exam(
            title="Review after deadline",
            opens_at=now - timedelta(hours=2),
            closes_at=now + timedelta(hours=1),
            duration_minutes=60,
            pass_mark=0,
        )
        question = self.add_question(expired_exam)
        expired_exam.publish()
        started_at = now - timedelta(minutes=61)
        attempt = ExamAttempt.objects.create(
            exam=expired_exam,
            student=self.student.profile,
            started_at=started_at,
            deadline_at=started_at + timedelta(minutes=self.exam.duration_minutes),
        )
        response = self.client.post(
            reverse(
                "exams:mark_question_for_review",
                args=(attempt.pk, question.pk),
            ),
            {"marked": "true"},
        )
        self.assertEqual(response.status_code, 410)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, ExamAttempt.Status.EXPIRED)
        self.assertTrue(Result.objects.filter(attempt=attempt).exists())

    def test_submission_is_idempotent_and_locks_saved_answers(self):
        attempt = self.start()
        self.client.post(
            reverse("exams:save_answer", args=(attempt.pk, self.question.pk)),
            {"selected_option": "A"},
        )
        submit_url = reverse("exams:submit_attempt", args=(attempt.pk,))
        self.assertEqual(self.client.post(submit_url).status_code, 302)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, ExamAttempt.Status.SUBMITTED)
        saved_at = attempt.submitted_at
        self.assertEqual(self.client.post(submit_url).status_code, 302)
        attempt.refresh_from_db()
        self.assertEqual(attempt.submitted_at, saved_at)
        finalized_save = self.client.post(
            reverse("exams:save_answer", args=(attempt.pk, self.question.pk)),
            {"selected_option": "D", "answer_version": "1", "save_token": str(uuid.uuid4())},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(finalized_save.status_code, 409)
        self.assertEqual(finalized_save.json(), {"error": "attempt_finalized"})
        answer = StudentAnswer.objects.get(attempt=attempt, question=self.question)
        answer.selected_option = "D"
        with self.assertRaises(ValidationError):
            answer.save()

    def test_closing_exam_revokes_an_active_attempt(self):
        attempt = self.start()
        self.exam.close()
        response = self.client.get(reverse("exams:attempt", args=(attempt.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "closed this examination")
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, ExamAttempt.Status.REVOKED)
        self.assertEqual(
            self.client.post(
                reverse("exams:save_answer", args=(attempt.pk, self.question.pk)),
                {"selected_option": "A"},
            ).status_code,
            409,
        )

    def test_confirmation_shows_unanswered_count_without_scores(self):
        attempt = self.start()
        response = self.client.get(reverse("exams:submit_confirmation", args=(attempt.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "2 question(s) are unanswered")
        self.assertContains(response, "Unanswered questions may receive no marks")
        self.assertContains(response, "Return to examination")
        self.assertContains(response, "button.dataset.submitting === 'true'")
        self.assertNotContains(response, "score")
        self.assertContains(response, "pending-save-warning")
        self.assertContains(response, "Object.keys(JSON.parse(localStorage.getItem(key) || '{}')).length")

    @skipUnless(
        shutil.which("chromium") and os.environ.get("RUN_BROWSER_TESTS") == "1",
        "Set RUN_BROWSER_TESTS=1 and install Chromium to run this browser test",
    )
    def test_browser_timeout_retries_old_save_and_preserves_newer_pending_answer(self):
        attempt = self.start()
        response = self.client.get(reverse("exams:attempt", args=(attempt.pk,)))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        marker = "<script>\n    (() => {\n      const secondsFromServer"
        self.assertIn(marker, html)
        mock_fetch = """<script>
          window.__saveCalls = 0;
          window.__firstToken = null;
          window.__retryToken = null;
          const recoveryForm = document.querySelector('.answer-form');
          localStorage.setItem('cbt-pending-answers-ATTEMPT_ID', JSON.stringify({
            [recoveryForm.dataset.question]: {
              option: 'A', expectedVersion: 0,
              token: '11111111-1111-4111-8111-111111111111'
            }
          }));
          window.fetch = (url, options) => {{
            window.__saveCalls += 1;
            const data = options.body;
            if (window.__saveCalls === 1) window.__firstToken = data.get('save_token');
            if (window.__saveCalls === 2) window.__retryToken = data.get('save_token');
            if (window.__saveCalls === 1) return new Promise((resolve, reject) => {
              const abort = () => reject(new DOMException('Aborted', 'AbortError'));
              options.signal.addEventListener('abort', abort, {once: true});
              if (options.signal.aborted) abort();
            });
            const questionId = Number(url.match(/question\\/(\\d+)\\/answer/)[1]);
            if (window.__saveCalls === 3) return Promise.resolve(new Response(
              JSON.stringify({error: 'attempt_expired'}),
              {status: 410, headers: {'content-type': 'application/json'}}
            ));
            return Promise.resolve(new Response(JSON.stringify({
              saved: true, question_id: questionId,
              selected_option: data.get('selected_option'),
              answer_version: Number(data.get('answer_version')) + 1,
              save_token: data.get('save_token')
            }), {status: 200, headers: {'content-type': 'application/json'}}));
          }};
        </script>"""
        mock_fetch = mock_fetch.replace("ATTEMPT_ID", str(attempt.pk))
        html = html.replace(marker, mock_fetch + marker, 1)
        harness = f"""<script>
          window.setTimeout(() => {{
            const form = document.querySelector('.answer-form');
            window.setTimeout(() => {{
              const newerChoice = form.querySelector('input[value="C"]');
              newerChoice.checked = true;
              newerChoice.dispatchEvent(new Event('change', {{bubbles: true}}));
            }}, 100);
          }}, 100);
          window.setTimeout(() => {{
            const key = 'cbt-pending-answers-{attempt.pk}';
            const pending = JSON.parse(localStorage.getItem(key) || '{{}}');
            const questionId = document.querySelector('.answer-form').dataset.question;
            document.body.dataset.testCalls = String(window.__saveCalls);
            document.body.dataset.testPending = String(Object.keys(pending).length);
            document.body.dataset.testPendingOption = pending[questionId] && pending[questionId].option;
            document.body.dataset.testSameRetryToken = String(window.__firstToken === window.__retryToken);
            document.body.dataset.testStatus = document.querySelector('.save-status').textContent;
          }}, 10000);
        </script>"""
        html = html.replace("</body>", harness + "</body>")

        browser_dom = run_chromium_page(html, 11000)

        self.assertIn('data-test-calls="3"', browser_dom)
        self.assertIn('data-test-same-retry-token="true"', browser_dom)
        self.assertIn('data-test-pending="1"', browser_dom)
        self.assertIn('data-test-pending-option="C"', browser_dom)
        self.assertIn('data-test-status="The exam expired or was closed. The server will finalize the attempt; pending answers may not have been saved."', browser_dom)

    @skipUnless(
        shutil.which("chromium") and os.environ.get("RUN_BROWSER_TESTS") == "1",
        "Set RUN_BROWSER_TESTS=1 and install Chromium to run this browser test",
    )
    def test_browser_timeout_retry_succeeds_then_saves_newer_queued_answer(self):
        attempt = self.start()
        html = self.client.get(reverse("exams:attempt", args=(attempt.pk,))).content.decode()
        marker = "<script>\n    (() => {\n      const secondsFromServer"
        self.assertIn(marker, html)
        prelude = """<script>
          window.__saveCalls = 0;
          window.__tokens = [];
          window.__requests = [];
          window.__answerVersion = 0;
          window.fetch = (url, options) => {
            window.__saveCalls += 1;
            const data = options.body;
            window.__tokens.push(data.get('save_token'));
            window.__requests.push(`${data.get('selected_option')}:${data.get('answer_version')}`);
            if (window.__saveCalls === 1) return new Promise((resolve, reject) => {
              const abort = () => reject(new DOMException('Aborted', 'AbortError'));
              options.signal.addEventListener('abort', abort, {once: true});
              if (options.signal.aborted) abort();
            });
            const questionId = Number(url.match(/question\\/(\\d+)\\/answer/)[1]);
            if (Number(data.get('answer_version')) !== window.__answerVersion) {
              return Promise.resolve(new Response(JSON.stringify({
                error: 'answer_version_conflict', current_version: window.__answerVersion
              }), {status: 409, headers: {'content-type': 'application/json'}}));
            }
            window.__answerVersion += 1;
            return Promise.resolve(new Response(JSON.stringify({
              saved: true, question_id: questionId,
              selected_option: data.get('selected_option'),
              answer_version: window.__answerVersion,
              save_token: data.get('save_token')
            }), {status: 200, headers: {'content-type': 'application/json'}}));
          };
        </script>"""
        html = html.replace(marker, prelude + marker, 1)
        harness = f"""<script>
          window.setTimeout(() => {{
            const form = document.querySelector('.answer-form');
            const old = form.querySelector('input[value="A"]');
            old.checked = true;
            old.dispatchEvent(new Event('change', {{bubbles: true}}));
            window.setTimeout(() => {{
              const newer = form.querySelector('input[value="C"]');
              newer.checked = true;
              newer.dispatchEvent(new Event('change', {{bubbles: true}}));
            }}, 100);
          }}, 50);
          window.setTimeout(() => {{
            const form = document.querySelector('.answer-form');
            const key = 'cbt-pending-answers-{attempt.pk}';
            const pending = JSON.parse(localStorage.getItem(key) || '{{}}');
            const questionId = form.dataset.question;
            document.body.dataset.testCalls = String(window.__saveCalls);
            document.body.dataset.testRequests = window.__requests.join(',');
            document.body.dataset.testSameRetryToken = String(window.__tokens[0] === window.__tokens[1]);
            document.body.dataset.testPendingCount = String(Object.keys(pending).length);
            document.body.dataset.testAnswerVersion = form.dataset.answerVersion;
            document.body.dataset.testStatus = form.querySelector('.save-status').textContent;
            document.body.dataset.testSummary = document.getElementById('save-summary').textContent;
            document.body.dataset.testQueuedOption = window.__tokens.length > 2
              ? (form.querySelector('input[value="C"]').checked ? 'C' : 'other') : 'missing';
          }}, 10500);
        </script>"""
        html = html.replace("</body>", harness + "</body>")

        browser_dom = run_chromium_page(html, 11500)

        self.assertIn('data-test-calls="3"', browser_dom)
        self.assertIn('data-test-same-retry-token="true"', browser_dom)
        self.assertIn('data-test-pending-count="0"', browser_dom)
        self.assertIn('data-test-answer-version="2"', browser_dom)
        self.assertIn('data-test-queued-option="C"', browser_dom)
        self.assertIn('data-test-status="Saved on the server."', browser_dom)
        self.assertIn('data-test-summary="All changes are saved on the server."', browser_dom)

    @skipUnless(
        shutil.which("chromium") and os.environ.get("RUN_BROWSER_TESTS") == "1",
        "Set RUN_BROWSER_TESTS=1 and install Chromium to run this browser test",
    )
    def test_browser_terminal_rejections_keep_answer_pending_without_success_message(self):
        attempt = self.start()
        html = self.client.get(reverse("exams:attempt", args=(attempt.pk,))).content.decode()
        marker = "<script>\n    (() => {\n      const secondsFromServer"
        prelude = """<script>
          window.fetch = () => Promise.resolve(new Response(
            JSON.stringify({error: 'forbidden'}),
            {status: 403, headers: {'content-type': 'application/json'}}
          ));
        </script>"""
        html = html.replace(marker, prelude + marker, 1)
        harness = f"""<script>
          window.setTimeout(() => {{
            const form = document.querySelector('.answer-form');
            const choice = form.querySelector('input[value="B"]');
            choice.checked = true;
            choice.dispatchEvent(new Event('change', {{bubbles: true}}));
          }}, 50);
          window.setTimeout(() => {{
            const key = 'cbt-pending-answers-{attempt.pk}';
            const pending = JSON.parse(localStorage.getItem(key) || '{{}}');
            document.body.dataset.testPendingCount = String(Object.keys(pending).length);
            document.body.dataset.testStatus = document.querySelector('.save-status').textContent;
            document.body.dataset.testSummary = document.getElementById('save-summary').textContent;
          }}, 500);
        </script>"""
        html = html.replace("</body>", harness + "</body>")

        browser_dom = run_chromium_page(html, 1000)

        self.assertIn('data-test-pending-count="1"', browser_dom)
        self.assertIn('data-test-status="The request was rejected by a security or access check.', browser_dom)
        self.assertIn('data-test-summary="1 answer is awaiting server confirmation.', browser_dom)
        self.assertNotIn('data-test-status="Saved on the server."', browser_dom)

    @skipUnless(
        shutil.which("chromium") and os.environ.get("RUN_BROWSER_TESTS") == "1",
        "Set RUN_BROWSER_TESTS=1 and install Chromium to run this browser test",
    )
    def test_browser_authentication_loss_keeps_answer_pending_and_redirects_to_login(self):
        attempt = self.start()
        html = self.client.get(reverse("exams:attempt", args=(attempt.pk,))).content.decode()
        marker = "<script>\n    (() => {\n      const secondsFromServer"
        prelude = """<script>
          window.fetch = () => Promise.resolve(new Response(
            JSON.stringify({error: 'authentication_required'}),
            {status: 401, headers: {'content-type': 'application/json'}}
          ));
        </script>"""
        html = html.replace(marker, prelude + marker, 1)
        html = html.replace(
            "window.location.assign(`${loginUrl}?next=${encodeURIComponent(window.location.pathname)}`);",
            "window.__loginRedirect = `${loginUrl}?next=${encodeURIComponent(window.location.pathname)}`;",
            1,
        )
        harness = f"""<script>
          window.history.replaceState({{}}, '', '/exams/attempt/{attempt.pk}/');
          window.setTimeout(() => {{
            const form = document.querySelector('.answer-form');
            const choice = form.querySelector('input[value="A"]');
            choice.checked = true;
            choice.dispatchEvent(new Event('change', {{bubbles: true}}));
          }}, 50);
          window.setTimeout(() => {{
            const key = 'cbt-pending-answers-1';
            const pending = JSON.parse(localStorage.getItem(key) || '{{}}');
            document.body.dataset.testPendingCount = String(Object.keys(pending).length);
            document.body.dataset.testRedirect = window.__loginRedirect || '';
            document.body.dataset.testStatus = document.querySelector('.save-status').textContent;
            document.body.dataset.testSummary = document.getElementById('save-summary').textContent;
          }}, 300);
        </script>"""
        html = html.replace("</body>", harness + "</body>")

        browser_dom = run_chromium_page(html, 700)

        self.assertIn('data-test-pending-count="1"', browser_dom)
        self.assertIn('data-test-redirect="/accounts/login/?next=%2Fexams%2Fattempt%2F', browser_dom)
        self.assertIn('data-test-status="Your sign-in has expired.', browser_dom)
        self.assertIn('data-test-summary="Your sign-in has expired.', browser_dom)
        self.assertNotIn('data-test-status="Saved on the server."', browser_dom)

    @skipUnless(
        shutil.which("chromium") and os.environ.get("RUN_BROWSER_TESTS") == "1",
        "Set RUN_BROWSER_TESTS=1 and install Chromium to run this browser test",
    )
    def test_browser_malformed_pending_storage_is_reported_and_replaced_on_new_save(self):
        attempt = self.start()
        html = self.client.get(reverse("exams:attempt", args=(attempt.pk,))).content.decode()
        marker = "<script>\n    (() => {\n      const secondsFromServer"
        prelude = f"""<script>
          localStorage.setItem('cbt-pending-answers-{attempt.pk}', '{{malformed');
          window.fetch = (url, options) => {{
            const data = options.body;
            const questionId = Number(url.match(/question\\/(\\d+)\\/answer/)[1]);
            return Promise.resolve(new Response(JSON.stringify({{
              saved: true, question_id: questionId,
              selected_option: data.get('selected_option'),
              answer_version: Number(data.get('answer_version')) + 1,
              save_token: data.get('save_token')
            }}), {{status: 200, headers: {{'content-type': 'application/json'}}}}));
          }};
        </script>"""
        html = html.replace(marker, prelude + marker, 1)
        harness = f"""<script>
          window.setTimeout(() => {{
            const summary = document.getElementById('save-summary');
            document.body.dataset.testMalformedWarning = String(
              summary.textContent.includes('Browser storage is unavailable')
            );
            document.body.dataset.testNotSaved = String(!summary.textContent.includes('All changes are saved'));
            const form = document.querySelector('.answer-form');
            const choice = form.querySelector('input[value="D"]');
            choice.checked = true;
            choice.dispatchEvent(new Event('change', {{bubbles: true}}));
          }}, 50);
          window.setTimeout(() => {{
            const key = 'cbt-pending-answers-{attempt.pk}';
            document.body.dataset.testStorageRepaired = String(
              Object.keys(JSON.parse(localStorage.getItem(key) || '{{}}')).length === 0
            );
            document.body.dataset.testAnswerStatus = document.querySelector('.save-status').textContent;
          }}, 400);
        </script>"""
        html = html.replace("</body>", harness + "</body>")

        browser_dom = run_chromium_page(html, 800)

        self.assertIn('data-test-malformed-warning="true"', browser_dom)
        self.assertIn('data-test-not-saved="true"', browser_dom)
        self.assertIn('data-test-storage-repaired="true"', browser_dom)
        self.assertIn('data-test-answer-status="Saved on the server."', browser_dom)

    @skipUnless(
        shutil.which("chromium") and os.environ.get("RUN_BROWSER_TESTS") == "1",
        "Set RUN_BROWSER_TESTS=1 and install Chromium to run this browser test",
    )
    def test_browser_storage_failure_during_recovery_warns_and_allows_manual_resave(self):
        attempt = self.start()
        html = self.client.get(reverse("exams:attempt", args=(attempt.pk,))).content.decode()
        marker = "<script>\n    (() => {\n      const secondsFromServer"
        self.assertIn(marker, html)
        prelude = f"""<script>
          localStorage.setItem('cbt-pending-answers-{attempt.pk}', JSON.stringify({{
            question: {{option: 'B', expectedVersion: 0, token: '11111111-1111-4111-8111-111111111111'}}
          }}));
          Object.defineProperty(window, 'localStorage', {{
            configurable: true,
            get() {{ throw new DOMException('Storage denied', 'SecurityError'); }}
          }});
          window.fetch = (url, options) => {{
            const data = options.body;
            const questionId = Number(url.match(/question\\/(\\d+)\\/answer/)[1]);
            return Promise.resolve(new Response(JSON.stringify({{
              saved: true, question_id: questionId,
              selected_option: data.get('selected_option'),
              answer_version: Number(data.get('answer_version')) + 1,
              save_token: data.get('save_token')
            }}), {{status: 200, headers: {{'content-type': 'application/json'}}}}));
          }};
        </script>"""
        html = html.replace(marker, prelude + marker, 1)
        harness = """<script>
          window.setTimeout(() => {
            const form = document.querySelector('.answer-form');
            const choice = form.querySelector('input[value="A"]');
            choice.checked = true;
            choice.dispatchEvent(new Event('change', {bubbles: true}));
          }, 50);
          window.setTimeout(() => {
            document.body.dataset.testMemoryWarning = String(
              document.getElementById('save-summary').textContent.includes('cannot be recovered after a refresh')
            );
            document.body.dataset.testNotClaimedRecovered = String(
              !document.getElementById('save-summary').textContent.includes('held only in memory')
            );
            document.body.dataset.testStatus = document.querySelector('.save-status').textContent;
          }, 500);
        </script>"""
        html = html.replace("</body>", harness + "</body>")
        browser_dom = run_chromium_page(html, 1000)
        self.assertIn('data-test-memory-warning="true"', browser_dom)
        self.assertIn('data-test-not-claimed-recovered="true"', browser_dom)
        self.assertIn('data-test-status="Saved on the server."', browser_dom)

    @skipUnless(
        shutil.which("chromium") and os.environ.get("RUN_BROWSER_TESTS") == "1",
        "Set RUN_BROWSER_TESTS=1 and install Chromium to run this browser test",
    )
    def test_browser_confirmation_blocks_pending_local_answer(self):
        attempt = self.start()
        html = self.client.get(
            reverse("exams:submit_confirmation", args=(attempt.pk,))
        ).content.decode()
        script_marker = f"    const key = 'cbt-pending-answers-{attempt.pk}';"
        self.assertIn(script_marker, html)
        preload = (
            f"    localStorage.setItem('cbt-pending-answers-{attempt.pk}', "
            "JSON.stringify({question: {option: 'A'}}));\n"
        )
        html = html.replace(script_marker, preload + script_marker, 1)
        harness = """<script>
          window.setTimeout(() => {
            const button = document.getElementById('final-submit-button');
            document.body.dataset.testDisabledOnLoad = String(button.disabled);
            button.disabled = false;
            const form = document.getElementById('final-submit-form');
            form.addEventListener('submit', event => window.setTimeout(() => {
              document.body.dataset.testSubmitPrevented = String(event.defaultPrevented);
            }, 0));
            form.requestSubmit();
          }, 50);
        </script>"""
        html = html.replace("</body>", harness + "</body>")
        browser_dom = run_chromium_page(html, 500)
        self.assertIn('data-test-disabled-on-load="true"', browser_dom)
        self.assertIn('data-test-submit-prevented="true"', browser_dom)

    @skipUnless(
        shutil.which("chromium") and os.environ.get("RUN_BROWSER_TESTS") == "1",
        "Set RUN_BROWSER_TESTS=1 and install Chromium to run this browser test",
    )
    def test_browser_question_navigation_keeps_unsaved_selection(self):
        attempt = self.start()
        html = self.client.get(reverse("exams:attempt", args=(attempt.pk,))).content.decode()
        harness = """<script>
          window.setTimeout(() => {
            const first = document.querySelector('.answer-form');
            const choice = first.querySelector('input[value="C"]');
            choice.checked = true;
            document.getElementById('next-question').click();
            const secondVisible = !document.querySelectorAll('.question[data-question-index]')[1].classList.contains('is-hidden');
            const firstHidden = document.querySelectorAll('.question[data-question-index]')[0].classList.contains('is-hidden');
            document.getElementById('prev-question').click();
            document.body.dataset.testSecondShown = String(secondVisible);
            document.body.dataset.testFirstHidden = String(firstHidden);
            document.body.dataset.testChoiceKept = String(
              document.querySelector('.answer-form input[value="C"]').checked
            );
            document.body.dataset.testFirstShownAgain = String(
              !document.querySelectorAll('.question[data-question-index]')[0].classList.contains('is-hidden')
            );
          }, 50);
        </script>"""
        html = html.replace("</body>", harness + "</body>")
        browser_dom = run_chromium_page(html, 400)
        self.assertIn('data-test-second-shown="true"', browser_dom)
        self.assertIn('data-test-first-hidden="true"', browser_dom)
        self.assertIn('data-test-choice-kept="true"', browser_dom)
        self.assertIn('data-test-first-shown-again="true"', browser_dom)
