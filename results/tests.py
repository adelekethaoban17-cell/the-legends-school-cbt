from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from unittest.mock import patch

from accounts.models import UserProfile
from exams.models import Exam, ExamAttempt, Question, StudentAnswer
from exams.tests import ExamSetupMixin

from .models import Result
from .services import finalize_and_grade_overdue_attempts, grade_attempt

User = get_user_model()


class ResultWorkflowTests(ExamSetupMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.student_enrollment = self.enroll(self.student)

    def enroll(self, user, arm=None, term=None):
        from academics.models import StudentEnrollment

        return StudentEnrollment.objects.create(
            student=user.profile, class_arm=arm or self.arm, term=term or self.term
        )

    def make_finalized_attempt(self, *, title="Graded exam", pass_mark=2, choices=None, expired=False):
        now = timezone.now()
        opens_at = now - (timedelta(minutes=10) if not expired else timedelta(hours=1))
        exam = self.make_exam(
            title=title,
            opens_at=opens_at,
            closes_at=now + timedelta(hours=2),
            duration_minutes=60 if not expired else 1,
            pass_mark=pass_mark,
        )
        questions = [
            self.add_question(
                exam,
                order=1,
                question_text="First?",
                option_a="A1", option_b="B1", option_c="C1", option_d="D1",
                correct_option=Question.Option.A,
                marks=2,
            ),
            self.add_question(
                exam,
                order=2,
                question_text="Second?",
                option_a="A2", option_b="B2", option_c="C2", option_d="D2",
                correct_option=Question.Option.C,
                marks=3,
            ),
            self.add_question(
                exam,
                order=3,
                question_text="Third?",
                option_a="A3", option_b="B3", option_c="C3", option_d="D3",
                correct_option=Question.Option.D,
                marks=5,
            ),
        ]
        exam.publish()
        started_at = now
        deadline_at = min(
            started_at + timedelta(minutes=exam.duration_minutes), exam.closes_at
        )
        attempt = ExamAttempt.objects.create(
            exam=exam,
            student=self.student.profile,
            started_at=started_at,
            deadline_at=deadline_at,
        )
        if choices is None:
            choices = (Question.Option.A, Question.Option.B, None)
        for question, choice in zip(questions, choices):
            if choice:
                StudentAnswer.objects.create(
                    attempt=attempt, question=question, selected_option=choice
                )
        if not expired:
            attempt.finalize(ExamAttempt.Status.SUBMITTED, at=now)
        return exam, attempt, questions

    def test_grading_sums_question_marks_and_counts_correct_incorrect_unanswered(self):
        exam, attempt, _questions = self.make_finalized_attempt(pass_mark=2)
        result, created = grade_attempt(attempt)
        self.assertTrue(created)
        self.assertEqual(result.total_questions, 3)
        self.assertEqual(result.correct_answers, 1)
        self.assertEqual(result.incorrect_answers, 1)
        self.assertEqual(result.unanswered_questions, 1)
        self.assertEqual(result.marks_awarded, 2)
        self.assertEqual(result.total_marks, 10)
        self.assertEqual(str(result.percentage), "20.00")
        self.assertTrue(result.passed)
        self.assertEqual(result.attempt.exam, exam)

    def test_pass_mark_boundary_passes_and_score_below_boundary_fails(self):
        _exam, passing_attempt, _ = self.make_finalized_attempt(
            title="Boundary pass", pass_mark=2
        )
        self.assertTrue(grade_attempt(passing_attempt)[0].passed)

        failed_exam, failed_attempt, questions = self.make_finalized_attempt(
            title="Below boundary", pass_mark=3
        )
        # The helper has created a unique student attempt with two marks; it must fail at 3.
        failed = grade_attempt(failed_attempt)[0]
        self.assertEqual(failed.marks_awarded, 2)
        self.assertFalse(failed.passed)
        self.assertEqual(failed_exam.pass_mark, 3)
        self.assertEqual(len(questions), 3)

    def test_only_finalized_attempts_can_be_graded_and_duplicate_grading_is_safe(self):
        exam, attempt, _questions = self.make_finalized_attempt()
        first, created = grade_attempt(attempt.pk)
        second, created_again = grade_attempt(attempt.pk)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Result.objects.filter(attempt=attempt).count(), 1)

        now = timezone.now()
        unfinished = ExamAttempt.objects.create(
            exam=exam,
            student=self.other_student_profile(),
            started_at=now,
            deadline_at=min(now + timedelta(minutes=exam.duration_minutes), exam.closes_at),
        )
        with self.assertRaises(ValidationError):
            grade_attempt(unfinished)

    def other_student_profile(self):
        user = User.objects.create_user(username="grade-other-student")
        self.enroll(user)
        return user.profile

    def test_expired_attempts_are_finalized_and_graded_without_student_requests(self):
        _exam, attempt, _questions = self.make_finalized_attempt(
            title="Expired without return", expired=True
        )
        now = attempt.deadline_at + timedelta(seconds=1)
        stats = finalize_and_grade_overdue_attempts(now=now)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, ExamAttempt.Status.EXPIRED)
        result = Result.objects.get(attempt=attempt)
        self.assertEqual(result.marks_awarded, 2)
        self.assertEqual(stats["finalized"], 1)
        self.assertEqual(stats["graded"], 1)
        repeat = finalize_and_grade_overdue_attempts(now=now)
        self.assertEqual(repeat["processed"], 0)

    def test_management_command_processes_expired_attempts(self):
        _exam, attempt, _questions = self.make_finalized_attempt(
            title="Command expiry", expired=True
        )
        output = StringIO()
        with patch("results.services.timezone.now", return_value=attempt.deadline_at + timedelta(seconds=1)):
            call_command("finalize_expired_attempts", stdout=output)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, ExamAttempt.Status.EXPIRED)
        self.assertTrue(Result.objects.filter(attempt=attempt).exists())
        self.assertIn("created 1 result(s)", output.getvalue())

    def test_student_submission_creates_result_immediately_but_keeps_it_unpublished(self):
        now = timezone.now()
        exam = self.make_exam(
            title="Submit and grade", opens_at=now - timedelta(minutes=5),
            closes_at=now + timedelta(hours=1), duration_minutes=30, pass_mark=1,
        )
        self.add_question(exam, marks=2)
        exam.publish()
        self.client.force_login(self.student)
        self.client.post(reverse("exams:start_attempt", args=(exam.pk,)))
        attempt = ExamAttempt.objects.get(exam=exam, student=self.student.profile)
        response = self.client.post(reverse("exams:submit_attempt", args=(attempt.pk,)))
        self.assertEqual(response.status_code, 302)
        attempt.refresh_from_db()
        result = Result.objects.get(attempt=attempt)
        self.assertEqual(attempt.status, ExamAttempt.Status.SUBMITTED)
        self.assertEqual(result.marks_awarded, 0)
        self.assertFalse(result.is_published)
        self.assertNotContains(
            self.client.get(reverse("results:student_results")), exam.title
        )

    def test_result_values_are_immutable_after_grading(self):
        _exam, attempt, _questions = self.make_finalized_attempt()
        result, _ = grade_attempt(attempt)
        result.marks_awarded = 10
        with self.assertRaises(ValidationError):
            result.save()


class ResultAccessAndPublicationTests(ExamSetupMixin, TestCase):
    def setUp(self):
        super().setUp()
        from academics.models import StudentEnrollment

        StudentEnrollment.objects.create(
            student=self.student.profile, class_arm=self.arm, term=self.term
        )
        self.exam, self.attempt, _ = ResultWorkflowTests.make_finalized_attempt(self)
        self.result, _ = grade_attempt(self.attempt)
        self.client.force_login(self.student)

    def test_unpublished_result_is_hidden_from_students_and_other_students(self):
        response = self.client.get(reverse("results:student_results"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.exam.title)
        self.assertEqual(
            self.client.get(
                reverse("results:student_result_detail", args=(self.result.pk,))
            ).status_code,
            404,
        )

        self.result.publish(self.admin)
        self.assertContains(
            self.client.get(reverse("results:student_results")), self.exam.title
        )
        other = self.make_user("private-results", UserProfile.Role.STUDENT)
        self.client.force_login(other)
        self.assertEqual(
            self.client.get(
                reverse("results:student_result_detail", args=(self.result.pk,))
            ).status_code,
            404,
        )

    def test_only_administrator_can_publish_or_withhold_results(self):
        with self.assertRaises(PermissionDenied):
            self.result.publish(self.teacher)
        with self.assertRaises(PermissionDenied):
            self.result.withhold(self.student)
        self.result.publish(self.admin)
        published_at = self.result.published_at
        self.result.publish(self.admin)
        self.assertEqual(self.result.published_at, published_at)
        self.result.withhold(self.admin)
        self.assertFalse(self.result.is_published)

    def test_student_result_page_displays_score_without_answers_or_correct_options(self):
        self.result.publish(self.admin)
        response = self.client.get(
            reverse("results:student_result_detail", args=(self.result.pk,))
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "20.00%")
        self.assertNotContains(response, "correct_option")
        self.assertNotContains(response, "A1")

    def test_teacher_can_see_only_results_for_assigned_exams_and_export_csv(self):
        self.client.force_login(self.teacher)
        summary = self.client.get(
            reverse("results:teacher_exam_summary", args=(self.exam.pk,))
        )
        self.assertEqual(summary.status_code, 200)
        self.assertContains(summary, "20.00%")
        response = self.client.get(reverse("results:teacher_exam_csv", args=(self.exam.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])
        self.assertIn("grade", response.content.decode().lower())

        other_exam = self.make_foreign_exam()
        self.assertEqual(
            self.client.get(
                reverse("results:teacher_exam_summary", args=(other_exam.pk,))
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("results:teacher_exam_csv", args=(other_exam.pk,))).status_code,
            404,
        )

    def make_foreign_exam(self):
        from academics.models import ClassArm, Subject, TeacherAssignment

        other_subject = Subject.objects.create(code="HIS", name="History")
        arm_b = ClassArm.objects.create(level=self.arm.level, name="C")
        other_assignment = TeacherAssignment.objects.create(
            teacher=self.other_teacher.profile,
            subject=other_subject,
            class_arm=arm_b,
            term=self.term,
        )
        now = timezone.now()
        exam = Exam.objects.create(
            title="Foreign class exam",
            instructions="Instructions",
            assignment=other_assignment,
            created_by=self.other_teacher.profile,
            opens_at=now - timedelta(minutes=5),
            closes_at=now + timedelta(hours=1),
            duration_minutes=30,
            pass_mark=0,
        )
        Question.objects.create(
            exam=exam, order=1, question_text="Question?", option_a="a", option_b="b",
            option_c="c", option_d="d", correct_option=Question.Option.A, marks=1,
        )
        exam.publish()
        return exam

    def test_teacher_and_student_roles_cannot_open_other_result_dashboards(self):
        self.client.force_login(self.student)
        self.assertEqual(
            self.client.get(reverse("results:teacher_dashboard")).status_code, 403
        )
        self.client.force_login(self.teacher)
        self.assertEqual(
            self.client.get(reverse("results:student_results")).status_code, 403
        )

    def test_result_admin_publication_action_is_administrator_only(self):
        permission = Permission.objects.get(
            content_type__app_label="results", codename="view_result"
        )
        self.admin.user_permissions.add(permission)
        change_permission = Permission.objects.get(
            content_type__app_label="results", codename="change_result"
        )
        self.admin.user_permissions.add(change_permission)
        self.client.force_login(self.admin)
        changelist_url = reverse("admin:results_result_changelist")
        response = self.client.get(changelist_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Withhold selected results")
        response = self.client.post(
            changelist_url,
            {"action": "publish_selected", "_selected_action": str(self.result.pk), "index": "0"},
        )
        self.assertEqual(response.status_code, 302)
        self.result.refresh_from_db()
        self.assertTrue(self.result.is_published)
        self.client.post(
            changelist_url,
            {"action": "withhold_selected", "_selected_action": str(self.result.pk), "index": "0"},
        )
        self.result.refresh_from_db()
        self.assertFalse(self.result.is_published)
