from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import UserProfile

from .models import Result


@admin.register(Result)
class ResultAdmin(admin.ModelAdmin):
    list_display = (
        "student_name",
        "exam_title",
        "marks_awarded",
        "total_marks",
        "percentage",
        "passed",
        "published_at",
    )
    list_filter = (
        "passed",
        "published_at",
        "attempt__exam__assignment__term__session",
        "attempt__exam__assignment__term__number",
    )
    search_fields = (
        "attempt__student__user__first_name",
        "attempt__student__user__last_name",
        "attempt__student__registration_number",
        "attempt__exam__title",
    )
    readonly_fields = tuple(field.name for field in Result._meta.fields)
    actions = ("publish_selected", "withhold_selected")

    @admin.display(description="Student", ordering="attempt__student__user__last_name")
    def student_name(self, obj):
        return obj.attempt.student.user.get_full_name() or obj.attempt.student.user.username

    @admin.display(description="Examination", ordering="attempt__exam__title")
    def exam_title(self, obj):
        return obj.attempt.exam.title

    def _is_administrator(self, user):
        if not user.is_active or not user.is_staff:
            return False
        if user.is_superuser:
            return True
        profile = getattr(user, "profile", None)
        return bool(profile and profile.role == UserProfile.Role.ADMINISTRATOR)

    def has_module_permission(self, request):
        return self._is_administrator(request.user) and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return self._is_administrator(request.user) and super().has_view_permission(request, obj)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return self._is_administrator(request.user) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            "attempt__student__user", "attempt__exam__assignment__subject"
        )

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    @admin.action(description="Publish selected results to students")
    def publish_selected(self, request, queryset):
        count = 0
        for result in queryset:
            try:
                result.publish(request.user)
                count += 1
            except (PermissionDenied, ValidationError) as exc:
                self.message_user(request, str(exc), level=messages.ERROR)
        if count:
            self.message_user(request, f"Published {count} result(s).", level=messages.SUCCESS)

    @admin.action(description="Withhold selected results from students")
    def withhold_selected(self, request, queryset):
        count = 0
        for result in queryset:
            try:
                result.withhold(request.user)
                count += 1
            except (PermissionDenied, ValidationError) as exc:
                self.message_user(request, str(exc), level=messages.ERROR)
        if count:
            self.message_user(request, f"Withheld {count} result(s).", level=messages.SUCCESS)
