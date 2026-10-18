from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.db.models import Q

from .models import UserProfile


class StudentSurnameAuthenticationBackend(ModelBackend):
    """Support the lowercase default and retain legacy surname-password accounts."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        user_model = get_user_model()
        if username is None:
            username = kwargs.get(user_model.USERNAME_FIELD)
        if username is None or password is None:
            return None

        try:
            user = user_model._default_manager.get_by_natural_key(username)
        except user_model.DoesNotExist:
            profile = (
                UserProfile.objects.filter(
                    Q(registration_number__iexact=username)
                    | Q(user__username__iexact=username)
                )
                .select_related("user")
                .first()
            )
            user = profile.user if profile else None

        if user is None:
            # Match ModelBackend's timing behavior for unknown usernames.
            user_model().set_password(password)
            return None

        profile = getattr(user, "profile", None)
        if (
            profile
            and profile.role == UserProfile.Role.STUDENT
            and profile.surname_password_login
        ):
            surname = user.last_name
            # Older imported accounts stored the title-case surname hash and
            # intentionally accepted case variants. Keep those credentials
            # working, while new lowercase hashes use exact matching below.
            if (
                surname
                and password.casefold() == surname.casefold()
                and user.check_password(surname)
                and self.user_can_authenticate(user)
            ):
                return user
            initial_password = surname.lower() if surname else ""
            if (
                initial_password
                and password == initial_password
                and user.check_password(password)
                and self.user_can_authenticate(user)
            ):
                return user

        # ModelBackend keeps staff and non-policy accounts case-sensitive, and
        # also supports a student's exact administrator-reset password.
        return super().authenticate(
            request,
            username=user.get_username(),
            password=password,
        )
