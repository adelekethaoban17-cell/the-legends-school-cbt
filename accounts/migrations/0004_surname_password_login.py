from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.db import migrations, models


def mark_existing_imported_students(apps, schema_editor):
    UserProfile = apps.get_model("accounts", "UserProfile")
    database = schema_editor.connection.alias
    profiles = UserProfile.objects.using(database).filter(
        role="student",
        registration_number__isnull=False,
    ).select_related("user")

    for profile in profiles.iterator():
        user = profile.user
        if user.username.casefold() != profile.registration_number.casefold() or not user.last_name:
            continue
        # The previous importer normalized surnames to title case. Check hashes
        # without changing any password hashes or storing password text.
        if any(
            check_password(candidate, user.password)
            for candidate in {user.last_name, user.last_name.casefold()}
        ):
            profile.surname_password_login = True
            profile.save(using=database, update_fields=("surname_password_login",))


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0003_userprofile_must_change_password"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="surname_password_login",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(mark_existing_imported_students, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="userprofile",
            name="must_change_password",
        ),
    ]
