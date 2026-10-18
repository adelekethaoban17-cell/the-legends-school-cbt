from datetime import timedelta
from decimal import Decimal
from tempfile import TemporaryDirectory

from django.contrib import admin
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from accounts.models import UserProfile
from academics.models import ClassArm, ClassLevel, StudentEnrollment, TeacherAssignment
from results.models import Result

from .admin import ExamQuestionInline
from .models import BankQuestion, Exam, ExamAttempt, Question, StudentAnswer
from .tests import ExamSetupMixin


class ExamBankSelectionTests(ExamSetupMixin, TestCase):
    def make_bank_question(self, **overrides):
        values = {
            "subject": self.subject,
            "class_level": self.arm.level,
            "topic": "Algebra",
            "difficulty": BankQuestion.Difficulty.MEDIUM,
            "question_text": "What is 2 + 2?",
            "option_a": "3",
            "option_b": "4",
            "option_c": "5",
            "option_d": "6",
            "correct_option": "B",
            "default_marks": 7,
            "created_by": self.teacher.profile,
        }
        values.update(overrides)
        return BankQuestion.objects.create(**values)

    def make_formset(self, exam, rows, *, initial=0, user=None):
        user = user or self.teacher
        request = RequestFactory().post("/admin/exams/exam/{}/change/".format(exam.pk))
        request.user = user
        formset_class = ExamQuestionInline(Exam, admin.site).get_formset(request, exam)
        prefix = formset_class.get_default_prefix()
        data = {
            prefix + "-TOTAL_FORMS": str(len(rows)),
            prefix + "-INITIAL_FORMS": str(initial),
            prefix + "-MIN_NUM_FORMS": "0",
            prefix + "-MAX_NUM_FORMS": "1000",
        }
        fields = (
            "id",
            "exam",
            "order",
            "bank_question",
            "question_text",
            "option_a",
            "option_b",
            "option_c",
            "option_d",
            "correct_option",
            "marks",
            "image",
            "DELETE",
        )
        for index, row in enumerate(rows):
            for field in fields:
                value = row.get(field, "")
                if value is None:
                    value = ""
                data[f"{prefix}-{index}-{field}"] = str(value.pk if hasattr(value, "pk") else value)
            data[f"{prefix}-{index}-exam"] = str(exam.pk)
        formset = formset_class(data=data, instance=exam, prefix=prefix)
        for form in formset.forms:
            form.empty_permitted = False
        return formset

    def bank_row(self, question, *, order=1, **overrides):
        row = {
            "order": order,
            "bank_question": question,
            "question_text": "",
            "option_a": "",
            "option_b": "",
            "option_c": "",
            "option_d": "",
            "correct_option": "",
            "marks": "",
            "image": "",
        }
        row.update(overrides)
        return row

    def test_bank_selection_copies_content_marks_and_order_into_independent_exam_questions(self):
        source = self.make_bank_question()
        second_source = self.make_bank_question(
            topic="Addition",
            question_text="What is 3 + 3?",
            option_a="5",
            option_b="6",
            option_c="7",
            option_d="8",
        )
        first_exam = self.make_exam()
        second_exam = self.make_exam(title="Second exam")

        first_formset = self.make_formset(
            first_exam,
            [self.bank_row(source, order=1), self.bank_row(second_source, order=2)],
        )
        self.assertTrue(first_formset.is_valid(), first_formset.errors)
        first_saved = first_formset.save()
        self.assertTrue(first_saved, f"initial={first_formset.initial_form_count()} extra={len(first_formset.extra_forms)} edit_only={first_formset.edit_only} changed={first_formset.forms[0].changed_data} cleaned={first_formset.forms[0].cleaned_data} deleted={first_formset.deleted_forms}")
        second_formset = self.make_formset(
            second_exam, [self.bank_row(source, order=1)]
        )
        self.assertTrue(second_formset.is_valid(), second_formset.errors)
        second_formset.save()

        copied = list(first_exam.questions.order_by("order"))
        other_copy = second_exam.questions.get()
        self.assertEqual([question.order for question in copied], [1, 2])
        self.assertEqual(copied[0].question_text, source.question_text)
        self.assertEqual(copied[0].option_b, source.option_b)
        self.assertEqual(copied[0].correct_option, source.correct_option)
        self.assertEqual(copied[0].marks, source.default_marks)
        self.assertEqual(copied[0].bank_question, source)
        self.assertEqual(other_copy.bank_question, source)
        self.assertIsNot(copied[0], other_copy)

        source.question_text = "Changed later in the bank"
        source.option_b = "Four changed"
        source.save()
        copied[0].refresh_from_db()
        other_copy.refresh_from_db()
        self.assertEqual(copied[0].question_text, "What is 2 + 2?")
        self.assertEqual(other_copy.question_text, "What is 2 + 2?")
        self.assertEqual(copied[0].option_b, "4")

    def test_bank_image_is_copied_to_exam_storage_for_each_exam(self):
        with TemporaryDirectory() as media_dir, override_settings(MEDIA_ROOT=media_dir):
            image = SimpleUploadedFile(
                "diagram.png", b"\x89PNG\r\n\x1a\n" + b"0" * 16
            )
            source = self.make_bank_question(image=image)
            exams = (self.make_exam(), self.make_exam(title="Second exam"))
            copies = []
            for exam in exams:
                formset = self.make_formset(exam, [self.bank_row(source)])
                self.assertTrue(formset.is_valid(), formset.errors)
                copies.extend(formset.save())
            self.assertTrue(copies[0].image.name.startswith("exam-questions/"), [q.image.name for q in copies])
            self.assertTrue(copies[1].image.name.startswith("exam-questions/"))
            self.assertNotEqual(copies[0].image.name, copies[1].image.name)
            self.assertEqual(copies[0].image.read(), copies[1].image.read())

    def test_unassigned_bank_question_id_is_rejected_server_side(self):
        source = self.make_bank_question(
            subject=self.other_assignment.subject,
            class_level=self.other_assignment.class_arm.level,
            created_by=self.other_teacher.profile,
        )
        exam = self.make_exam()
        formset = self.make_formset(exam, [self.bank_row(source)])

        self.assertFalse(formset.is_valid())
        self.assertIn("Select a valid choice", str(formset.errors))
        self.assertEqual(exam.questions.count(), 0)

    def test_authorized_but_exam_incompatible_bank_question_is_rejected(self):
        level_two = ClassLevel.objects.get(code=ClassLevel.Code.JSS2)
        arm_two, _created = ClassArm.objects.get_or_create(level=level_two, name="A")
        TeacherAssignment.objects.create(
            teacher=self.teacher.profile,
            subject=self.other_assignment.subject,
            class_arm=arm_two,
            term=self.term,
        )
        source = self.make_bank_question(
            subject=self.other_assignment.subject,
            class_level=level_two,
            created_by=self.teacher.profile,
        )
        exam = self.make_exam()
        formset = self.make_formset(exam, [self.bank_row(source)])

        self.assertFalse(formset.is_valid())
        self.assertIn("different subject", str(formset.errors))
        self.assertEqual(exam.questions.count(), 0)

    def test_authorized_but_different_class_level_question_is_rejected(self):
        level_two = ClassLevel.objects.get(code=ClassLevel.Code.JSS2)
        arm_two, _created = ClassArm.objects.get_or_create(level=level_two, name="A")
        TeacherAssignment.objects.create(
            teacher=self.teacher.profile,
            subject=self.subject,
            class_arm=arm_two,
            term=self.term,
        )
        source = self.make_bank_question(class_level=level_two)
        exam = self.make_exam()
        formset = self.make_formset(exam, [self.bank_row(source)])

        self.assertFalse(formset.is_valid())
        self.assertIn("different class level", str(formset.errors))
        self.assertEqual(exam.questions.count(), 0)

    def test_empty_manual_question_row_has_clear_required_field_errors(self):
        formset = self.make_formset(self.make_exam(), [self.bank_row(None)])

        self.assertFalse(formset.is_valid())
        self.assertIn("Enter the question text", str(formset.errors))

    def test_duplicate_bank_question_selection_is_rejected_before_saving(self):
        source = self.make_bank_question()
        exam = self.make_exam()
        formset = self.make_formset(
            exam,
            [self.bank_row(source, order=1), self.bank_row(source, order=2)],
        )

        self.assertFalse(formset.is_valid())
        self.assertIn("Select each bank question only once", str(formset.non_form_errors()))
        self.assertEqual(exam.questions.count(), 0)

    def test_manual_question_and_existing_exam_content_are_preserved(self):
        exam = self.make_exam()
        manual = self.add_question(exam, order=1)
        source = self.make_bank_question()
        formset = self.make_formset(
            exam,
            [
                {
                    "id": manual.pk,
                    "exam": exam.pk,
                    "order": 1,
                    "bank_question": "",
                    "question_text": manual.question_text,
                    "option_a": manual.option_a,
                    "option_b": manual.option_b,
                    "option_c": manual.option_c,
                    "option_d": manual.option_d,
                    "correct_option": manual.correct_option,
                    "marks": manual.marks,
                },
                self.bank_row(source, order=2),
            ],
            initial=1,
        )

        self.assertTrue(formset.is_valid(), formset.errors)
        formset.save()
        manual.refresh_from_db()
        self.assertEqual(exam.questions.count(), 2)
        self.assertEqual(manual.question_text, "What is 2 + 2?")
        self.assertIsNone(manual.bank_question_id)
        self.assertEqual(exam.questions.order_by("order").last().bank_question, source)

    def test_published_and_closed_exam_questions_remain_immutable(self):
        source = self.make_bank_question()
        now = timezone.now()
        for status in (Exam.Status.PUBLISHED, Exam.Status.CLOSED):
            exam = self.make_exam(
                title=f"{status} exam",
                opens_at=now - timedelta(minutes=5),
                closes_at=now + timedelta(hours=1),
                duration_minutes=30,
            )
            self.add_question(exam)
            exam.publish()
            if status == Exam.Status.CLOSED:
                exam.close()
                exam.refresh_from_db()
            before_count = exam.questions.count()
            formset = self.make_formset(exam, [self.bank_row(source)])
            self.assertFalse(formset.is_valid())
            self.assertEqual(exam.questions.count(), before_count)

            request = RequestFactory().post("/admin/")
            request.user = self.teacher
            inline = ExamQuestionInline(Exam, admin.site)
            self.assertFalse(inline.has_add_permission(request, exam))
            self.assertFalse(inline.has_change_permission(request, exam))

    def test_existing_attempt_answers_and_result_survive_rejected_edit(self):
        now = timezone.now()
        exam = self.make_exam(
            opens_at=now - timedelta(minutes=5),
            closes_at=now + timedelta(hours=1),
            duration_minutes=30,
            pass_mark=5,
        )
        question = self.add_question(exam)
        StudentEnrollment.objects.create(
            student=self.student.profile, class_arm=self.arm, term=self.term
        )
        exam.publish()
        attempt = ExamAttempt.objects.create(
            exam=exam,
            student=self.student.profile,
            started_at=now,
            deadline_at=now + timedelta(minutes=30),
        )
        StudentAnswer.objects.create(
            attempt=attempt, question=question, selected_option=Question.Option.B
        )
        attempt.finalize(ExamAttempt.Status.SUBMITTED, at=now + timedelta(minutes=1))
        result = Result.objects.create(
            attempt=attempt,
            total_questions=1,
            correct_answers=1,
            incorrect_answers=0,
            unanswered_questions=0,
            marks_awarded=5,
            total_marks=5,
            percentage=Decimal("100.00"),
            passed=True,
        )
        source = self.make_bank_question()
        formset = self.make_formset(exam, [self.bank_row(source)])

        self.assertFalse(formset.is_valid())
        self.assertEqual(exam.questions.count(), 1)
        self.assertEqual(StudentAnswer.objects.filter(attempt=attempt).count(), 1)
        self.assertEqual(Result.objects.get(pk=result.pk).marks_awarded, 5)


class ExamQuestionInlinePermissionTests(ExamSetupMixin, TestCase):
    def test_teacher_inline_offers_only_questions_in_exam_subject_and_level(self):
        source = self.make_bank_question()
        exam = self.make_exam()
        request = RequestFactory().get("/admin/")
        request.user = self.teacher
        formset_class = ExamQuestionInline(Exam, admin.site).get_formset(request, exam)
        form = formset_class.form(instance=Question(exam=exam), request=request)
        self.assertIn(source, form.fields["bank_question"].queryset)
        self.assertFalse(
            form.fields["bank_question"].queryset.filter(
                subject=self.other_assignment.subject
            ).exists()
        )

    def make_bank_question(self, **overrides):
        values = {
            "subject": self.subject,
            "class_level": self.arm.level,
            "topic": "Algebra",
            "difficulty": BankQuestion.Difficulty.MEDIUM,
            "question_text": "What is 2 + 2?",
            "option_a": "3",
            "option_b": "4",
            "option_c": "5",
            "option_d": "6",
            "correct_option": "B",
            "default_marks": 1,
            "created_by": self.teacher.profile,
        }
        values.update(overrides)
        return BankQuestion.objects.create(**values)
