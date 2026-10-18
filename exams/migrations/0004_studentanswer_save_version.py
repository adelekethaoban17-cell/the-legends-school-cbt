from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("exams", "0003_remove_examattempt_exams_attempt_status_valid_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="studentanswer",
            name="answer_version",
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="studentanswer",
            name="last_save_token",
            field=models.CharField(blank=True, editable=False, max_length=36, null=True),
        ),
    ]
