from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .models import UserProfile

User = get_user_model()


class UserProfileInline(admin.StackedInline):
    model = UserProfile
    can_delete = False
    extra = 0
    max_num = 1
    fields = ("role", "registration_number")


class UserAdmin(DjangoUserAdmin):
    inlines = (UserProfileInline,)

    def get_inline_instances(self, request, obj=None):
        if obj is None:
            return []
        return super().get_inline_instances(request, obj)

    def get_inline_instances(self, request, obj=None):
        if obj is None:
            return []
        return super().get_inline_instances(request, obj)

    def _is_school_administrator(self, request):
        user = request.user
        if not user.is_active or not user.is_staff:
            return False
        if user.is_superuser:
            return True
        profile = getattr(user, "profile", None)
        return profile is not None and profile.role == UserProfile.Role.ADMINISTRATOR

    def has_module_permission(self, request):
        return self._is_school_administrator(request) and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return self._is_school_administrator(request) and super().has_view_permission(request, obj)

    def has_add_permission(self, request):
        return self._is_school_administrator(request) and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return self._is_school_administrator(request) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return self._is_school_administrator(request) and super().has_delete_permission(request, obj)


admin.site.unregister(User)
admin.site.register(User, UserAdmin)
