import csv
import io
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.db import DatabaseError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from academics.models import ClassLevel, TeacherAssignment

from .csv_import import (
    CSV_HEADERS,
    MAX_IMPORT_ROWS,
    MAX_UPLOAD_BYTES,
    _safe_csv_cell,
    template_csv_bytes,
)
from .models import BankQuestion
from .tests import ExamSetupMixin


class QuestionBankCSVImportTests(ExamSetupMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.staging_directory = TemporaryDirectory()
        self.addCleanup(self.staging_directory.cleanup)
        override = override_settings(QUESTION_BANK_IMPORT_TMP_DIR=self.staging_directory.name)
        override.enable()
        self.addCleanup(override.disable)
        self.client.force_login(self.teacher)

    def csv_bytes(self, rows=None, headers=CSV_HEADERS):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(headers)
        for row in rows if rows is not None else [self.row_values()]:
            writer.writerow(row)
        return output.getvalue().encode("utf-8")

    def row_values(self, question="What is 2 + 2?", *, topic="Algebra", option_b="4"):
        return [topic, "easy", question, "3", option_b, "5", "6", "B", "1"]

    def upload_preview(self, contents=None, *, subject=None, class_level=None, filename="questions.csv"):
        return self.client.post(
            reverse("exams:question_bank_import"),
            {
                "action": "preview",
                "subject": (subject or self.subject).pk,
                "class_level": (class_level or self.arm.level).pk,
                "csv_file": SimpleUploadedFile(
                    filename,
                    self.csv_bytes() if contents is None else contents,
                    "text/csv",
                ),
            },
        )

    def confirm(self, token, *, checkbox=True, extra=None):
        data = {"action": "confirm", "batch_token": token}
        if checkbox:
            data["confirm_import"] = "yes"
        if extra:
            data.update(extra)
        return self.client.post(reverse("exams:question_bank_import"), data)

    def make_existing_question(self):
        return BankQuestion.objects.create(
            subject=self.subject,
            class_level=self.arm.level,
            topic="Existing topic",
            difficulty=BankQuestion.Difficulty.EASY,
            question_text="What is 2 + 2?",
            option_a="3",
            option_b="4",
            option_c="5",
            option_d="6",
            correct_option="B",
            default_marks=1,
            created_by=self.teacher.profile,
        )

    def test_valid_csv_preview_does_not_write_until_confirmed(self):
        preview = self.upload_preview()

        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "1 valid row")
        self.assertContains(preview, "Confirm and import all rows")
        self.assertEqual(BankQuestion.objects.count(), 0)
        self.assertTrue(preview.context["batch_token"])

    def test_confirmed_import_saves_all_valid_rows(self):
        preview = self.upload_preview(
            self.csv_bytes(
                [
                    self.row_values("What is 2 + 2?"),
                    ["Addition", "easy", "What is 3 + 3?", "5", "6", "7", "8", "B", "1"],
                ]
            )
        )

        response = self.confirm(preview.context["batch_token"])

        self.assertRedirects(response, reverse("exams:question_bank"))
        self.assertEqual(BankQuestion.objects.count(), 2)
        imported = BankQuestion.objects.order_by("question_text")
        self.assertEqual(imported[0].subject, self.subject)
        self.assertEqual(imported[0].class_level, self.arm.level)
        self.assertEqual(imported[0].created_by, self.teacher.profile)

    def test_invalid_row_preview_lists_errors_and_never_offers_confirmation(self):
        bad = ["Algebra", "impossible", "", "same", "same", "5", "6", "E", "0"]
        response = self.upload_preview(self.csv_bytes([bad]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Difficulty must be easy, medium, or hard")
        self.assertContains(response, "Correct option must be A, B, C, or D")
        self.assertContains(response, "valid row")
        self.assertNotContains(response, "Confirm and import all rows")
        self.assertEqual(BankQuestion.objects.count(), 0)

    def test_missing_headers_and_malformed_csv_are_reported(self):
        missing = self.upload_preview(self.csv_bytes(headers=("topic", "question_text")))
        self.assertContains(missing, "Missing required columns")
        malformed = self.upload_preview(b'topic,difficulty,question_text,option_a,option_b,option_c,option_d,correct_option,default_marks\n"broken')
        self.assertContains(malformed, "Malformed CSV")
        self.assertEqual(BankQuestion.objects.count(), 0)

    def test_invalid_utf8_empty_file_and_inconsistent_rows_are_reported(self):
        invalid_encoding = self.upload_preview(b"\xff\xfeinvalid", filename="bad.csv")
        self.assertContains(invalid_encoding, "valid UTF-8")
        empty = self.upload_preview(b"")
        self.assertContains(empty, "submitted file is empty")
        inconsistent = self.upload_preview(self.csv_bytes() + b"too,few\n")
        self.assertContains(inconsistent, "Expected 9 columns but found 2")
        self.assertEqual(BankQuestion.objects.count(), 0)

    def test_duplicate_questions_inside_file_are_reported_by_row(self):
        rows = [self.row_values(), self.row_values(topic="A different topic")]

        response = self.upload_preview(self.csv_bytes(rows))

        self.assertContains(response, "Duplicate question content")
        self.assertContains(response, "row 2")
        self.assertEqual(BankQuestion.objects.count(), 0)

    def test_duplicate_against_existing_question_is_rejected_in_preview(self):
        self.make_existing_question()

        response = self.upload_preview()

        self.assertContains(response, "A matching question already exists")
        self.assertNotContains(response, "Confirm and import all rows")
        self.assertEqual(BankQuestion.objects.count(), 1)

    def test_teacher_cannot_import_for_unassigned_subject_or_class(self):
        other = self.other_assignment.subject
        wrong_subject = self.upload_preview(subject=other)
        self.assertContains(wrong_subject, "Select a valid choice")
        level_two = ClassLevel.objects.get(code=ClassLevel.Code.JSS2)
        wrong_class = self.upload_preview(class_level=level_two)
        self.assertEqual(wrong_class.status_code, 200)
        self.assertContains(wrong_class, "Select a valid choice")
        self.assertEqual(BankQuestion.objects.count(), 0)

    def test_upload_size_and_row_limits_are_enforced(self):
        too_large = self.upload_preview(b"a" * (MAX_UPLOAD_BYTES + 1))
        self.assertContains(too_large, "1 MB or smaller")
        many_rows = [self.row_values(f"Question {index} + 2?", topic=f"Topic {index}", option_b=f"{index + 2}") for index in range(MAX_IMPORT_ROWS + 1)]
        too_many = self.upload_preview(self.csv_bytes(many_rows))
        self.assertContains(too_many, f"more than {MAX_IMPORT_ROWS} question rows")
        self.assertEqual(BankQuestion.objects.count(), 0)

    def test_question_lengths_marks_difficulty_and_mcq_options_are_validated(self):
        long_topic = "x" * 81
        too_long = self.row_values(topic=long_topic)
        invalid_values = [
            too_long,
            ["T", "easy", "x" * 10_001, "a", "b", "c", "d", "A", "1"],
            ["T", "easy", "q", "x" * 501, "b", "c", "d", "A", "1"],
            ["T", "easy", "q", "a", "b", "c", "d", "A", "101"],
            ["T", "easy", "q", "a", "a", "c", "d", "A", "1"],
        ]
        response = self.upload_preview(self.csv_bytes(invalid_values))
        self.assertContains(response, "Topic must be 80 characters or fewer")
        self.assertContains(response, "Question text must be 10000 characters or fewer")
        self.assertContains(response, "Option A must be 500 characters or fewer")
        self.assertContains(response, "Marks must be a whole number from 1 to 100")
        self.assertContains(response, "answer options must be different")
        self.assertEqual(BankQuestion.objects.count(), 0)

    def test_confirm_requires_explicit_checkbox_and_revalidates_assignment(self):
        preview = self.upload_preview()
        token = preview.context["batch_token"]
        unchecked = self.confirm(token, checkbox=False)
        self.assertContains(unchecked, "Tick the confirmation box")
        self.assertEqual(BankQuestion.objects.count(), 0)

        TeacherAssignment.objects.filter(
            teacher=self.teacher.profile,
            subject=self.subject,
            class_arm=self.arm,
            term=self.term,
        ).delete()
        unauthorized = self.confirm(token)
        self.assertContains(unauthorized, "no longer authorized")
        self.assertEqual(BankQuestion.objects.count(), 0)

    def test_confirmation_reparses_staged_file_instead_of_trusting_hidden_content(self):
        preview = self.upload_preview()
        response = self.confirm(
            preview.context["batch_token"],
            extra={"question_text": "Injected hidden content", "option_a": "forged"},
        )

        self.assertRedirects(response, reverse("exams:question_bank"))
        self.assertEqual(BankQuestion.objects.get().question_text, "What is 2 + 2?")

    def test_batch_save_is_atomic_when_a_later_row_fails(self):
        rows = [
            self.row_values("What is 2 + 2?"),
            ["Addition", "easy", "What is 3 + 3?", "5", "6", "7", "8", "B", "1"],
        ]
        preview = self.upload_preview(self.csv_bytes(rows))
        original_save = BankQuestion.save
        save_count = 0

        def fail_second_save(instance, *args, **kwargs):
            nonlocal save_count
            save_count += 1
            if save_count == 2:
                raise DatabaseError("simulated database failure")
            return original_save(instance, *args, **kwargs)

        with patch.object(BankQuestion, "save", new=fail_second_save):
            response = self.confirm(preview.context["batch_token"])

        self.assertContains(response, "No questions were imported")
        self.assertEqual(BankQuestion.objects.count(), 0)

    def test_repeated_confirmation_does_not_import_the_batch_twice(self):
        preview = self.upload_preview()
        token = preview.context["batch_token"]

        first = self.confirm(token)
        repeated = self.confirm(token)

        self.assertRedirects(first, reverse("exams:question_bank"))
        self.assertContains(repeated, "already been confirmed")
        self.assertEqual(BankQuestion.objects.count(), 1)

    def test_question_text_is_escaped_and_download_template_is_safe_csv(self):
        rows = [self.row_values("<script>alert(1)</script>")]
        preview = self.upload_preview(self.csv_bytes(rows))
        self.assertContains(preview, "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertNotContains(preview, "<script>alert(1)</script>")

        template = self.client.get(reverse("exams:question_bank_import_template"))
        self.assertEqual(template.status_code, 200)
        self.assertIn(b"text/csv", template["Content-Type"].encode())
        self.assertTrue(template.content.startswith(b"topic,difficulty"))
        self.assertEqual(_safe_csv_cell("=1+1"), "'=1+1")
        self.assertIn(b"What is 2 + 2?", template_csv_bytes())
