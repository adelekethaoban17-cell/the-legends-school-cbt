from django.contrib import admin

from accounts.models import UserProfile

from .models import (
    AcademicSession,
    AcademicTerm,
    ClassArm,
    ClassLevel,
    StudentEnrollment,
    Subject,
    TeacherAssignment,
)


class SchoolAdministratorOnlyAdmin:
    """Keep academic records out of staff admin accounts without the school admin role."""

    def _can_manage_academics(self, request):
        user = request.user
        if not user.is_active or not user.is_staff:
            return False
        if user.is_superuser:
            return True
        profile = getattr(user, "profile", None)
        return profile is not None and profile.role == UserProfile.Role.ADMINISTRATOR

    def has_module_permission(self, request):
        return self._can_manage_academics(request) and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return self._can_manage_academics(request) and super().has_view_permission(request, obj)

    def has_add_permission(self, request):
        return self._can_manage_academics(request) and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return self._can_manage_academics(request) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return self._can_manage_academics(request) and super().has_delete_permission(request, obj)


@admin.register(AcademicSession)
class AcademicSessionAdmin(SchoolAdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("name", "start_date", "end_date", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name",)
    ordering = ("-start_date",)


@admin.register(AcademicTerm)
class AcademicTermAdmin(SchoolAdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("session", "number", "start_date", "end_date")
    list_filter = ("session", "number")
    search_fields = ("session__name",)
    list_select_related = ("session",)


@admin.register(ClassLevel)
class ClassLevelAdmin(SchoolAdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("code",)
    ordering = ("code",)


@admin.register(ClassArm)
class ClassArmAdmin(SchoolAdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("code", "level", "name")
    list_filter = ("level",)
    search_fields = ("level__code", "name")
    list_select_related = ("level",)


@admin.register(Subject)
class SubjectAdmin(SchoolAdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("code", "name", "is_active")
    list_filter = ("is_active",)
    search_fields = ("code", "name")


@admin.register(TeacherAssignment)
class TeacherAssignmentAdmin(SchoolAdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("teacher", "subject", "class_arm", "term")
    list_filter = ("term__session", "term__number", "class_arm__level", "subject")
    search_fields = (
        "teacher__user__username",
        "teacher__user__first_name",
        "teacher__user__last_name",
        "subject__name",
        "class_arm__level__code",
    )
    list_select_related = ("teacher__user", "subject", "class_arm__level", "term__session")


@admin.register(StudentEnrollment)
class StudentEnrollmentAdmin(SchoolAdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("student", "class_arm", "term", "status", "enrolled_on")
    list_filter = ("term__session", "term__number", "class_arm__level", "status")
    search_fields = (
        "student__user__username",
        "student__user__first_name",
        "student__user__last_name",
        "student__registration_number",
    )
    list_select_related = ("student__user", "class_arm__level", "term__session")
