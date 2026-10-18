from django.db import migrations, models


def preserve_existing_question_order(apps, schema_editor):
    ExamAttempt = apps.get_model("exams", "ExamAttempt")
    Question = apps.get_model("exams", "Question")
    database = schema_editor.connection.alias
    for attempt in ExamAttempt.objects.using(database).iterator():
        order = list(
            Question.objects.using(database)
            .filter(exam_id=attempt.exam_id)
            .order_by("order", "pk")
            .values_list("pk", flat=True)
        )
        ExamAttempt.objects.using(database).filter(pk=attempt.pk).update(question_order=order)


class Migration(migrations.Migration):
    dependencies = [("exams", "0005_question_image_bankquestion_question_bank_question_and_more")]

    operations = [
        migrations.AddField(
            model_name="examattempt",
            name="question_order",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.RunPython(preserve_existing_question_order, migrations.RunPython.noop),
    ]
