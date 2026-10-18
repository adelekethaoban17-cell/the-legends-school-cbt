from django.db import migrations, models


def add_senior_secondary_levels(apps, schema_editor):
    ClassLevel = apps.get_model("academics", "ClassLevel")
    database = schema_editor.connection.alias
    for code in ("SS1", "SS2", "SS3"):
        ClassLevel.objects.using(database).get_or_create(code=code)


class Migration(migrations.Migration):

    dependencies = [
        ("academics", "0002_seed_jss_levels"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="classlevel",
            name="academics_class_level_valid",
        ),
        migrations.AlterField(
            model_name="classlevel",
            name="code",
            field=models.CharField(
                choices=[
                    ("JSS1", "JSS 1"),
                    ("JSS2", "JSS 2"),
                    ("JSS3", "JSS 3"),
                    ("SS1", "SS 1"),
                    ("SS2", "SS 2"),
                    ("SS3", "SS 3"),
                ],
                max_length=4,
                unique=True,
            ),
        ),
        migrations.AddConstraint(
            model_name="classlevel",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    code__in=("JSS1", "JSS2", "JSS3", "SS1", "SS2", "SS3")
                ),
                name="academics_class_level_valid",
            ),
        ),
        migrations.RunPython(add_senior_secondary_levels),
    ]
