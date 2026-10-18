"""PostgreSQL-only race test; SQLite lacks row-level SELECT FOR UPDATE behavior."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import timedelta
import uuid

from django.db import close_old_connections
from django.test import Client, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from academics.models import StudentEnrollment
from exams.models import ExamAttempt, Question
from results.models import Result

from .tests import ExamSetupMixin


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentSubmissionTests(ExamSetupMixin, TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        super().setUp()
        StudentEnrollment.objects.create(
            student=self.student.profile, class_arm=self.arm, term=self.term
        )
        now = timezone.now()
        self.exam = self.make_exam(
            opens_at=now - timedelta(minutes=5),
            closes_at=now + timedelta(hours=2),
            duration_minutes=60,
            pass_mark=1,
        )
        question = self.add_question(self.exam)
        self.exam.publish()
        self.attempt = ExamAttempt.objects.create(
            exam=self.exam,
            student=self.student.profile,
            started_at=now,
            deadline_at=now + timedelta(minutes=60),
        )
        from exams.models import StudentAnswer

        StudentAnswer.objects.create(
            attempt=self.attempt, question=question, selected_option=Question.Option.B
        )

    def test_two_simultaneous_submissions_finalize_and_grade_once(self):
        barrier = Barrier(2)
        submit_url = reverse("exams:submit_attempt", args=(self.attempt.pk,))
        user_id = self.student.pk

        def submit_once():
            close_old_connections()
            try:
                client = Client()
                client.force_login(type(self.student).objects.get(pk=user_id))
                barrier.wait(timeout=10)
                response = client.post(submit_url)
                return response.status_code
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(lambda _index: submit_once(), range(2)))

        self.assertEqual(statuses, [302, 302])
        self.attempt.refresh_from_db()
        self.assertEqual(self.attempt.status, ExamAttempt.Status.SUBMITTED)
        self.assertEqual(Result.objects.filter(attempt=self.attempt).count(), 1)
        self.assertEqual(Result.objects.get(attempt=self.attempt).marks_awarded, 5)

    def test_concurrent_stale_answer_versions_cannot_overwrite_each_other(self):
        question = self.exam.questions.get()
        save_url = reverse("exams:save_answer", args=(self.attempt.pk, question.pk))
        barrier = Barrier(2)
        user_id = self.student.pk
        tokens = [str(uuid.uuid4()), str(uuid.uuid4())]
        options = [Question.Option.A, Question.Option.D]

        def save_once(index):
            close_old_connections()
            try:
                client = Client()
                client.force_login(type(self.student).objects.get(pk=user_id))
                barrier.wait(timeout=10)
                response = client.post(
                    save_url,
                    {
                        "selected_option": options[index],
                        "answer_version": "0",
                        "save_token": tokens[index],
                    },
                    HTTP_ACCEPT="application/json",
                )
                return options[index], response.status_code
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(save_once, range(2)))

        self.assertCountEqual([status for _option, status in responses], [200, 409])
        accepted_option = next(option for option, status in responses if status == 200)
        answer = self.attempt.answers.get(question=question)
        self.assertEqual(answer.selected_option, accepted_option)
        self.assertEqual(answer.answer_version, 1)

    def test_expiry_racing_with_save_and_timeout_finalizes_and_grades_once(self):
        now = timezone.now()
        ExamAttempt.objects.filter(pk=self.attempt.pk).update(
            started_at=now - timedelta(minutes=2),
            deadline_at=now - timedelta(minutes=1),
        )
        save_url = reverse(
            "exams:save_answer", args=(self.attempt.pk, self.exam.questions.get().pk)
        )
        timeout_url = reverse("exams:timeout_attempt", args=(self.attempt.pk,))
        barrier = Barrier(2)
        user_id = self.student.pk

        def race_request(path, *, save=False):
            close_old_connections()
            try:
                client = Client()
                client.force_login(type(self.student).objects.get(pk=user_id))
                barrier.wait(timeout=10)
                if save:
                    response = client.post(
                        path,
                        {
                            "selected_option": Question.Option.B,
                            "answer_version": "0",
                            "save_token": str(uuid.uuid4()),
                        },
                        HTTP_ACCEPT="application/json",
                    )
                else:
                    response = client.post(path)
                return response.status_code
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            save_future = executor.submit(race_request, save_url, save=True)
            timeout_future = executor.submit(race_request, timeout_url)
            save_status = save_future.result()
            timeout_status = timeout_future.result()

        self.assertIn(save_status, (409, 410))
        self.assertEqual(timeout_status, 302)
        self.attempt.refresh_from_db()
        self.assertEqual(self.attempt.status, ExamAttempt.Status.EXPIRED)
        self.assertEqual(self.attempt.answers.count(), 0)
        self.assertEqual(Result.objects.filter(attempt=self.attempt).count(), 1)
        self.assertEqual(Result.objects.get(attempt=self.attempt).marks_awarded, 0)
