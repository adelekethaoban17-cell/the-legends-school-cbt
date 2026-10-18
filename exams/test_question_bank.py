from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from academics.models import ClassArm, ClassLevel, TeacherAssignment

from .models import BankQuestion
from .tests import ExamSetupMixin


class QuestionBankViewTests(ExamSetupMixin, TestCase):
    def make_bank_question(self, **overrides):
        values = {
            "subject": self.subject,
            "class_level": self.arm.level,
            "topic": "Algebra",
            "difficulty": BankQuestion.Difficulty.EASY,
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

    def form_data(self, **overrides):
        values = {
            "subject": self.subject.pk,
            "class_level": self.arm.level_id,
            "topic": "Algebra",
            "difficulty": BankQuestion.Difficulty.EASY,
            "question_text": "What is 2 + 2?",
            "option_a": "3",
            "option_b": "4",
            "option_c": "5",
            "option_d": "6",
            "correct_option": "B",
            "default_marks": 1,
        }
        values.update(overrides)
        return values

    def test_teacher_can_create_view_edit_and_delete_an_unattached_question(self):
        self.client.force_login(self.teacher)
        listing = self.client.get(reverse("exams:question_bank"))
        self.assertEqual(listing.status_code, 200)

        created = self.client.post(
            reverse("exams:question_bank_create"), self.form_data()
        )
        self.assertRedirects(created, reverse("exams:question_bank"))
        question = BankQuestion.objects.get()
        self.assertEqual(question.created_by, self.teacher.profile)
        self.assertContains(self.client.get(reverse("exams:question_bank")), "What is 2 + 2?")

        changed = self.client.post(
            reverse("exams:question_bank_edit", args=(question.pk,)),
            self.form_data(topic="Fractions", question_text="What is one half?"),
        )
        self.assertRedirects(changed, reverse("exams:question_bank"))
        question.refresh_from_db()
        self.assertEqual(question.topic, "Fractions")

        deleted = self.client.post(reverse("exams:question_bank_delete", args=(question.pk,)))
        self.assertRedirects(deleted, reverse("exams:question_bank"))
        self.assertFalse(BankQuestion.objects.exists())

    def test_only_active_teachers_and_administrators_can_open_the_bank(self):
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse("exams:question_bank")).status_code, 403)
        inactive = self.make_user("inactive", "teacher")
        inactive.is_active = False
        inactive.save(update_fields=("is_active",))
        self.client.force_login(inactive)
        self.assertEqual(
            self.client.get(reverse("exams:question_bank")).status_code, 302
        )
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("exams:question_bank")).status_code, 200)

    def test_teacher_cannot_view_or_edit_another_teachers_question(self):
        question = self.make_bank_question(
            subject=self.other_assignment.subject,
            class_level=self.other_assignment.class_arm.level,
            created_by=self.other_teacher.profile,
        )
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(reverse("exams:question_bank")).status_code, 200)
        self.assertEqual(
            self.client.get(reverse("exams:question_bank_edit", args=(question.pk,))).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse("exams:question_bank_delete", args=(question.pk,))).status_code,
            404,
        )

    def test_teacher_cannot_create_a_question_for_an_unassigned_subject(self):
        level_two = ClassLevel.objects.get(code=ClassLevel.Code.JSS2)
        arm_two, _created = ClassArm.objects.get_or_create(level=level_two, name="A")
        TeacherAssignment.objects.create(
            teacher=self.teacher.profile,
            subject=self.other_assignment.subject,
            class_arm=arm_two,
            term=self.term,
        )
        self.client.force_login(self.teacher)
        data = self.form_data(
            subject=self.other_assignment.subject_id,
            class_level=self.arm.level_id,
        )
        response = self.client.post(reverse("exams:question_bank_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "not assigned to this subject and class level")
        self.assertEqual(BankQuestion.objects.count(), 0)

    def test_invalid_and_duplicate_content_is_rejected(self):
        self.client.force_login(self.teacher)
        invalid = self.client.post(
            reverse("exams:question_bank_create"), self.form_data(option_d="")
        )
        self.assertEqual(invalid.status_code, 200)
        self.assertEqual(BankQuestion.objects.count(), 0)

        self.make_bank_question()
        duplicate = self.client.post(
            reverse("exams:question_bank_create"),
            self.form_data(question_text="  WHAT IS 2 + 2?  ", option_a=" 3 "),
        )
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(BankQuestion.objects.count(), 1)
        self.assertContains(duplicate, "already exists")

    def test_valid_question_image_is_saved_and_invalid_image_is_rejected(self):
        self.client.force_login(self.teacher)
        png = SimpleUploadedFile("question.png", b"\x89PNG\r\n\x1a\n" + b"0" * 16)
        with TemporaryDirectory() as media_dir, override_settings(MEDIA_ROOT=media_dir):
            data = self.form_data()
            data["image"] = png
            response = self.client.post(
                reverse("exams:question_bank_create"), data
            )
            self.assertRedirects(response, reverse("exams:question_bank"))
            question = BankQuestion.objects.get()
            self.assertTrue(question.image.name.startswith("question-bank/"))

            bad = SimpleUploadedFile("question.png", b"not an image")
            bad_data = self.form_data(
                question_text="What is 5 + 5?",
                option_a="9",
                option_b="10",
                option_c="11",
                option_d="12",
            )
            bad_data["image"] = bad
            response = self.client.post(
                reverse("exams:question_bank_create"),
                bad_data,
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(BankQuestion.objects.count(), 1)

    def test_a_bank_question_attached_to_an_exam_cannot_be_deleted(self):
        question = self.make_bank_question()
        exam = self.make_exam()
        self.add_question(exam, bank_question=question)
        self.client.force_login(self.teacher)

        response = self.client.post(reverse("exams:question_bank_delete", args=(question.pk,)))

        self.assertRedirects(response, reverse("exams:question_bank"))
        self.assertTrue(BankQuestion.objects.filter(pk=question.pk).exists())
