from datetime import date, timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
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
from exams.models import Exam, ExamAttempt, Question, StudentAnswer
from results.models import Result


User = get_user_model()


class CompleteSchoolWorkflowTests(TestCase):
    """Exercise a representative school workflow across the app boundaries."""

    def setUp(self):
        self.admin = self.make_user("workflow-admin", UserProfile.Role.ADMINISTRATOR, staff=True)
        self.teacher = self.make_user("workflow-teacher", UserProfile.Role.TEACHER, staff=True)
        self.other_teacher = self.make_user(
            "workflow-other-teacher", UserProfile.Role.TEACHER, staff=True
        )
        self.student = self.make_user("workflow-student", UserProfile.Role.STUDENT)
        self.admin.user_permissions.add(*Permission.objects.filter(
            content_type__app_label__in=("exams", "results"),
            codename__in=("view_exam", "change_exam", "view_result", "change_result"),
        ))

        self.session = AcademicSession.objects.create(
            name="2032/2033", start_date=date(2032, 9, 1), end_date=date(2033, 7, 31)
        )
        self.term = AcademicTerm.objects.create(
            session=self.session,
            number=AcademicTerm.Number.FIRST,
            start_date=date(2032, 9, 1),
            end_date=date(2032, 12, 20),
        )
        level = ClassLevel.objects.get(code=ClassLevel.Code.JSS2)
        self.arm = ClassArm.objects.create(level=level, name="A")
        self.subject = Subject.objects.create(code="INT-MATH", name="Integrated Mathematics")
        self.assignment = TeacherAssignment.objects.create(
            teacher=self.teacher.profile,
            subject=self.subject,
            class_arm=self.arm,
            term=self.term,
        )
        StudentEnrollment.objects.create(
            student=self.student.profile, class_arm=self.arm, term=self.term
        )

        other_arm = ClassArm.objects.create(level=level, name="B")
        other_subject = Subject.objects.create(code="INT-SCI", name="Integrated Science")
        other_assignment = TeacherAssignment.objects.create(
            teacher=self.other_teacher.profile,
            subject=other_subject,
            class_arm=other_arm,
            term=self.term,
        )

        now = timezone.now()
        self.exam = Exam.objects.create(
            title="JSS2 Mathematics Assessment",
            instructions="Select the best answer for every question.",
            assignment=self.assignment,
            created_by=self.teacher.profile,
            opens_at=now - timedelta(minutes=10),
            closes_at=now + timedelta(hours=2),
            duration_minutes=60,
            pass_mark=5,
        )
        self.question_one = self.add_question(
            self.exam,
            1,
            "What is 2 + 2?",
            "wrong-choice-one",
            "choice-secret-correct",
            "wrong-choice-three",
            "wrong-choice-four",
            "B",
            5,
        )
        self.question_two = self.add_question(
            self.exam, 2, "What is 3 + 3?", "5", "6", "7", "8", "B", 5
        )
        self.other_exam = Exam.objects.create(
            title="Other teacher's assessment",
            instructions="Choose an answer.",
            assignment=other_assignment,
            created_by=self.other_teacher.profile,
            opens_at=now - timedelta(minutes=10),
            closes_at=now + timedelta(hours=2),
            duration_minutes=60,
            pass_mark=0,
        )
        self.add_question(self.other_exam, 1, "Question?", "A", "B", "C", "D", "A", 1)

    @staticmethod
    def make_user(username, role, staff=False):
        user = User.objects.create_user(
            username=username, password="workflow-test-password", is_staff=staff
        )
        user.profile.role = role
        user.profile.save()
        return user

    @staticmethod
    def add_question(exam, order, text, option_a, option_b, option_c, option_d, correct, marks):
        return Question.objects.create(
            exam=exam,
            order=order,
            question_text=text,
            option_a=option_a,
            option_b=option_b,
            option_c=option_c,
            option_d=option_d,
            correct_option=correct,
            marks=marks,
        )

    def admin_action(self, model_name, action, object_id):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse(f"admin:{model_name}_changelist"),
            {"action": action, "_selected_action": str(object_id), "index": "0"},
        )
        self.assertEqual(response.status_code, 302)
        return response

    def test_admin_student_teacher_exam_to_published_result_workflow(self):
        self.assertEqual(self.admin.profile.role, UserProfile.Role.ADMINISTRATOR)
        self.assertEqual(self.teacher.profile.role, UserProfile.Role.TEACHER)
        self.assertEqual(self.student.profile.role, UserProfile.Role.STUDENT)
        self.assertEqual(self.assignment.teacher, self.teacher.profile)
        self.assertEqual(self.student.profile.enrollments.get().class_arm, self.arm)

        # An authorized administrator publishes the teacher-prepared exam.
        self.admin_action("exams_exam", "publish_selected", self.exam.pk)
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.status, Exam.Status.PUBLISHED)
        self.assertIsNotNone(self.exam.published_at)

        # The enrolled student starts, answers, refreshes/resumes, and submits.
        self.client.force_login(self.student)
        dashboard = self.client.get(reverse("accounts:student_dashboard"))
        self.assertContains(dashboard, self.exam.title)
        self.assertNotContains(dashboard, self.other_exam.title)
        self.assertEqual(
            self.client.get(reverse("exams:instructions", args=(self.exam.pk,))).status_code,
            200,
        )
        start = self.client.post(reverse("exams:start_attempt", args=(self.exam.pk,)))
        self.assertEqual(start.status_code, 302)
        attempt = ExamAttempt.objects.get(exam=self.exam, student=self.student.profile)
        answer_url = reverse(
            "exams:save_answer", args=(attempt.pk, self.question_one.pk)
        )
        self.assertEqual(self.client.post(answer_url, {"selected_option": "B"}).status_code, 302)
        self.assertEqual(
            StudentAnswer.objects.get(attempt=attempt, question=self.question_one).selected_option,
            "B",
        )
        self.client.get(reverse("exams:attempt", args=(attempt.pk,)))
        self.assertContains(self.client.get(reverse("exams:attempt", args=(attempt.pk,))), 'value="B" checked')
        self.assertEqual(
            self.client.post(
                reverse("exams:save_answer", args=(attempt.pk, self.question_two.pk)),
                {"selected_option": "A"},
            ).status_code,
            302,
        )

        submit_url = reverse("exams:submit_attempt", args=(attempt.pk,))
        self.assertEqual(self.client.post(submit_url).status_code, 302)
        self.assertEqual(self.client.post(submit_url).status_code, 302)
        attempt.refresh_from_db()
        result = Result.objects.get(attempt=attempt)
        self.assertEqual(attempt.status, ExamAttempt.Status.SUBMITTED)
        self.assertEqual(Result.objects.filter(attempt=attempt).count(), 1)
        self.assertEqual(result.marks_awarded, 5)
        self.assertEqual(result.total_marks, 10)
        self.assertEqual(str(result.percentage), "50.00")
        self.assertTrue(result.passed)  # exact pass-mark boundary
        self.assertFalse(result.is_published)
        self.assertNotContains(self.client.get(reverse("results:student_results")), self.exam.title)
        self.assertNotContains(
            self.client.get(reverse("results:student_result_detail", args=(result.pk,))),
            "correct_option",
            status_code=404,
        )

        # A different student cannot inspect the unpublished or private result.
        unauthorized_student = self.make_user("workflow-unenrolled", UserProfile.Role.STUDENT)
        self.client.force_login(unauthorized_student)
        self.assertEqual(
            self.client.get(reverse("results:student_result_detail", args=(result.pk,))).status_code,
            404,
        )

        # The administrator publishes through Django Admin; the student then sees only their score.
        self.admin_action("results_result", "publish_selected", result.pk)
        self.client.force_login(self.student)
        detail = self.client.get(reverse("results:student_result_detail", args=(result.pk,)))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "50.00%")
        self.assertNotContains(detail, "correct_option")
        self.assertNotContains(detail, self.question_one.question_text)
        self.assertNotContains(detail, self.question_one.option_b)

        self.client.force_login(self.teacher)
        summary = self.client.get(reverse("results:teacher_exam_summary", args=(self.exam.pk,)))
        self.assertEqual(summary.status_code, 200)
        self.assertContains(summary, "50.00%")
        csv_response = self.client.get(reverse("results:teacher_exam_csv", args=(self.exam.pk,)))
        self.assertEqual(csv_response.status_code, 200)
        self.assertIn("workflow-student", csv_response.content.decode())
        self.assertEqual(
            self.client.get(
                reverse("results:teacher_exam_summary", args=(self.other_exam.pk,))
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("results:teacher_exam_csv", args=(self.other_exam.pk,))).status_code,
            404,
        )

        self.admin_action("results_result", "withhold_selected", result.pk)
        self.client.force_login(self.student)
        self.assertEqual(
            self.client.get(reverse("results:student_result_detail", args=(result.pk,))).status_code,
            404,
        )

    def test_expired_attempt_is_processed_without_browser_return(self):
        now = timezone.now()
        other_student = self.make_user("workflow-expired-student", UserProfile.Role.STUDENT)
        StudentEnrollment.objects.create(
            student=other_student.profile, class_arm=self.arm, term=self.term
        )
        started = now - timedelta(minutes=59)
        expired_exam = Exam.objects.create(
            title="Expired background assessment",
            instructions="Choose an answer.",
            assignment=self.assignment,
            created_by=self.teacher.profile,
            opens_at=now - timedelta(hours=2),
            closes_at=now + timedelta(hours=1),
            duration_minutes=60,
            pass_mark=5,
        )
        expired_question = self.add_question(
            expired_exam, 1, "Background question?", "A1", "B1", "C1", "D1", "B", 5
        )
        expired_exam.publish()
        attempt = ExamAttempt.objects.create(
            exam=expired_exam,
            student=other_student.profile,
            started_at=started,
            deadline_at=started + timedelta(minutes=self.exam.duration_minutes),
        )
        StudentAnswer.objects.create(
            attempt=attempt, question=expired_question, selected_option="B"
        )
        # Move the server deadline into the past to simulate the student never returning.
        ExamAttempt.objects.filter(pk=attempt.pk).update(deadline_at=now - timedelta(seconds=1))
        output = StringIO()
        call_command("finalize_expired_attempts", stdout=output)
        attempt.refresh_from_db()
        result = Result.objects.get(attempt=attempt)
        self.assertEqual(attempt.status, ExamAttempt.Status.EXPIRED)
        self.assertEqual(result.marks_awarded, 5)
        self.assertTrue(result.passed)
        self.assertFalse(result.is_published)
        self.assertIn("finalized 1", output.getvalue())
