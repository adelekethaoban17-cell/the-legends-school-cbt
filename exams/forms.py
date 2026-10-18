from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef
from django.forms.models import BaseInlineFormSet

from academics.models import ClassLevel, Subject, TeacherAssignment

from .models import BankQuestion, Exam, Question
from .csv_import import MAX_UPLOAD_BYTES


class BankQuestionForm(forms.ModelForm):
    class Meta:
        model = BankQuestion
        fields = (
            "subject",
            "class_level",
            "topic",
            "difficulty",
            "question_text",
            "option_a",
            "option_b",
            "option_c",
            "option_d",
            "correct_option",
            "default_marks",
            "image",
        )
        widgets = {"question_text": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, profile, **kwargs):
        super().__init__(*args, **kwargs)
        self.profile = profile
        if profile.role == profile.Role.TEACHER:
            assignments = TeacherAssignment.objects.filter(teacher=profile)
            self.fields["subject"].queryset = Subject.objects.filter(
                teacher_assignments__teacher=profile
            ).distinct()
            self.fields["class_level"].queryset = ClassLevel.objects.filter(
                arms__teacher_assignments__teacher=profile
            ).distinct()
        else:
            self.fields["subject"].queryset = Subject.objects.all()
            self.fields["class_level"].queryset = ClassLevel.objects.all()
            assignments = TeacherAssignment.objects.all()
        self.assignments = assignments

    def clean(self):
        cleaned = super().clean()
        subject = cleaned.get("subject")
        class_level = cleaned.get("class_level")
        if (
            self.profile.role == self.profile.Role.TEACHER
            and subject
            and class_level
            and not self.assignments.filter(
                subject=subject, class_arm__level=class_level
            ).exists()
        ):
            raise ValidationError("You are not assigned to this subject and class level.")
        return cleaned


class ExamManagementForm(forms.ModelForm):
    status = forms.ChoiceField(
        choices=((Exam.Status.DRAFT, "Save as draft"), (Exam.Status.PUBLISHED, "Publish")),
        initial=Exam.Status.DRAFT,
        help_text="Publishing requires at least one valid question and a pass mark within the total marks.",
    )

    class Meta:
        model = Exam
        fields = (
            "title",
            "instructions",
            "assignment",
            "opens_at",
            "closes_at",
            "duration_minutes",
            "pass_mark",
        )
        widgets = {
            "instructions": forms.Textarea(attrs={"rows": 4}),
            "opens_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "closes_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        }

    def __init__(self, *args, profile, **kwargs):
        super().__init__(*args, **kwargs)
        self.profile = profile
        self.fields["assignment"].queryset = TeacherAssignment.objects.filter(
            teacher=profile
        ).select_related("subject", "class_arm__level", "term__session")


class BankQuestionCSVImportForm(forms.Form):
    subject = forms.ModelChoiceField(queryset=Subject.objects.none())
    class_level = forms.ModelChoiceField(queryset=ClassLevel.objects.none())
    csv_file = forms.FileField(
        label="CSV file",
        help_text="UTF-8 CSV only; maximum size 1 MB.",
        widget=forms.ClearableFileInput(attrs={"accept": ".csv,text/csv"}),
    )

    def __init__(self, *args, profile, **kwargs):
        super().__init__(*args, **kwargs)
        self.profile = profile
        if profile.role == profile.Role.TEACHER:
            assignments = TeacherAssignment.objects.filter(teacher=profile)
            self.assignments = assignments
            self.fields["subject"].queryset = Subject.objects.filter(
                teacher_assignments__teacher=profile
            ).distinct()
            self.fields["class_level"].queryset = ClassLevel.objects.filter(
                arms__teacher_assignments__teacher=profile
            ).distinct()
        else:
            self.assignments = TeacherAssignment.objects.all()
            self.fields["subject"].queryset = Subject.objects.all()
            self.fields["class_level"].queryset = ClassLevel.objects.all()

    def clean_csv_file(self):
        csv_file = self.cleaned_data["csv_file"]
        if csv_file.size > MAX_UPLOAD_BYTES:
            raise ValidationError("The CSV file must be 1 MB or smaller.")
        if not csv_file.name.lower().endswith(".csv"):
            raise ValidationError("Choose a .csv file.")
        return csv_file

    def clean(self):
        cleaned = super().clean()
        subject = cleaned.get("subject")
        class_level = cleaned.get("class_level")
        if (
            self.profile.role == self.profile.Role.TEACHER
            and subject
            and class_level
            and not self.assignments.filter(
                subject=subject, class_arm__level=class_level
            ).exists()
        ):
            raise ValidationError("You are not assigned to this subject and class level.")
        return cleaned


class ExamQuestionInlineForm(forms.ModelForm):
    request = None

    class Meta:
        model = Question
        fields = (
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
        )

    def __init__(self, *args, request=None, **kwargs):
        super().__init__(*args, **kwargs)
        request = request or self.request
        bank_questions = BankQuestion.objects.select_related("subject", "class_level")
        profile = getattr(getattr(request, "user", None), "profile", None)
        if profile and profile.role == profile.Role.TEACHER:
            assignment_match = TeacherAssignment.objects.filter(
                teacher=profile,
                subject_id=OuterRef("subject_id"),
                class_arm__level_id=OuterRef("class_level_id"),
            )
            bank_questions = bank_questions.annotate(
                teacher_has_assignment=Exists(assignment_match)
            ).filter(teacher_has_assignment=True)
        exam = getattr(self.instance, "exam", None)
        if exam and exam.assignment_id:
            bank_questions = bank_questions.filter(
                subject_id=exam.assignment.subject_id,
                class_level_id=exam.assignment.class_arm.level_id,
            )
        self.fields["bank_question"].queryset = bank_questions

        # A bank selection supplies any empty content fields. Manual rows are
        # still checked as required in clean(), on the server.
        for name in (
            "question_text",
            "option_a",
            "option_b",
            "option_c",
            "option_d",
            "correct_option",
            "marks",
        ):
            self.fields[name].required = False

    def has_changed(self):
        if self.empty_permitted:
            question_fields = (
                "bank_question",
                "question_text",
                "option_a",
                "option_b",
                "option_c",
                "option_d",
                "correct_option",
                "image",
            )
            if not any(
                self.data.get(self.add_prefix(name)) or self.files.get(self.add_prefix(name))
                for name in question_fields
            ):
                return False
        return super().has_changed()

    def clean(self):
        cleaned = super().clean()
        bank_question = cleaned.get("bank_question")
        content_fields = (
            "question_text",
            "option_a",
            "option_b",
            "option_c",
            "option_d",
            "correct_option",
        )
        if bank_question:
            for name in content_fields:
                if not cleaned.get(name):
                    cleaned[name] = getattr(bank_question, name)
            if not cleaned.get("marks"):
                cleaned["marks"] = bank_question.default_marks
            if not cleaned.get("image") and bank_question.image:
                cleaned["image"] = bank_question.image
        elif "bank_question" not in self.errors:
            for name in (*content_fields, "marks"):
                if cleaned.get(name) in (None, ""):
                    self.add_error(name, "This field is required for a manually entered question.")
        return cleaned


class ExamQuestionInlineFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        selected = set()
        for form in self.forms:
            cleaned = getattr(form, "cleaned_data", {})
            if cleaned.get("DELETE"):
                continue
            bank_question = cleaned.get("bank_question")
            if bank_question and bank_question.pk in selected:
                raise ValidationError("Select each bank question only once for this exam.")
            if bank_question:
                selected.add(bank_question.pk)

    def save_new_objects(self, commit=True):
        """Save validated inline rows that contain cleaned question data."""
        self.new_objects = []
        for form in self.extra_forms:
            if not getattr(form, "cleaned_data", None):
                continue
            if self.can_delete and self._should_delete_form(form):
                continue
            self.new_objects.append(self.save_new(form, commit=commit))
            if not commit:
                self.saved_forms.append(form)
        return self.new_objects
