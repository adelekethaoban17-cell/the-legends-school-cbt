from django import forms

from academics.models import AcademicTerm, ClassArm

from .bulk_registration import MAX_CSV_BYTES


class BulkStudentRegistrationForm(forms.Form):
    class_arm = forms.ModelChoiceField(queryset=ClassArm.objects.select_related("level"))
    term = forms.ModelChoiceField(queryset=AcademicTerm.objects.select_related("session"))
    csv_file = forms.FileField(label="Student CSV file")

    def clean_csv_file(self):
        uploaded_file = self.cleaned_data["csv_file"]
        if uploaded_file.size > MAX_CSV_BYTES:
            raise forms.ValidationError("The CSV file must be 1 MB or smaller.")
        if not uploaded_file.name.lower().endswith(".csv"):
            raise forms.ValidationError("Choose a .csv file.")
        return uploaded_file
