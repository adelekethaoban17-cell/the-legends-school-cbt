from django.contrib import admin, messages
from django.core.exceptions import ValidationError

from accounts.models import UserProfile

from .forms import ExamQuestionInlineForm, ExamQuestionInlineFormSet
from .models import Exam, Question


class ExamQuestionInline(admin.TabularInline):
    model = Question
    formset = ExamQuestionInlineFormSet
    extra = 3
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
    ordering = ("order",)

    def get_formset(self, request, obj=None, **kwargs):
        form_class = type(
            "AuthorizedExamQuestionInlineForm",
            (ExamQuestionInlineForm,),
            {"request": request},
        )
        kwargs["form"] = form_class
        return super().get_formset(request, obj, **kwargs)

    def _can_edit_questions(self, request, obj=None):
        if obj is None:
            return True
        return obj.status == Exam.Status.DRAFT and obj.can_be_managed_by(request.user)

    def has_add_permission(self, request, obj=None):
        return self._can_edit_questions(request, obj) and super().has_add_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return self._can_edit_questions(request, obj) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return self._can_edit_questions(request, obj) and super().has_delete_permission(request, obj)


@admin.register(Exam)
class ExamAdmin(admin.ModelAdmin):
    list_display = ("title", "subject_name", "class_name", "term", "opens_at", "status")
    list_filter = ("status", "assignment__term__session", "assignment__term__number")
    search_fields = ("title", "assignment__subject__name", "assignment__class_arm__level__code")
    list_select_related = (
        "created_by__user",
        "assignment__teacher__user",
        "assignment__subject",
        "assignment__class_arm__level",
        "assignment__term__session",
    )
    fields = (
        "title",
        "instructions",
        "assignment",
        "opens_at",
        "closes_at",
        "duration_minutes",
        "pass_mark",
        "status",
        "created_by",
        "published_at",
        "closed_at",
    )
    readonly_fields = ("status", "created_by", "published_at", "closed_at")
    inlines = (ExamQuestionInline,)
    actions = ("publish_selected", "close_selected")

    @admin.display(description="Subject", ordering="assignment__subject__name")
    def subject_name(self, obj):
        return obj.assignment.subject.name

    @admin.display(description="Class", ordering="assignment__class_arm__level__code")
    def class_name(self, obj):
        return obj.assignment.class_arm.code

    def _has_allowed_role(self, user):
        if not user.is_active or not user.is_staff:
            return False
        if user.is_superuser:
            return True
        profile = getattr(user, "profile", None)
        return profile is not None and profile.role in (
            UserProfile.Role.ADMINISTRATOR,
            UserProfile.Role.TEACHER,
        )

    def has_module_permission(self, request):
        return self._has_allowed_role(request.user) and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        if not self._has_allowed_role(request.user):
            return False
        if obj is not None and not obj.can_be_managed_by(request.user):
            return False
        return super().has_view_permission(request, obj)

    def has_add_permission(self, request):
        return self._has_allowed_role(request.user) and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        if not self._has_allowed_role(request.user):
            return False
        if obj is not None:
            if not obj.can_be_managed_by(request.user) or obj.status == Exam.Status.CLOSED:
                return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if not self._has_allowed_role(request.user):
            return False
        if obj is not None and obj.status != Exam.Status.DRAFT:
            return False
        if obj is not None and not obj.can_be_managed_by(request.user):
            return False
        return super().has_delete_permission(request, obj)

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        user = request.user
        if user.is_superuser:
            return queryset
        profile = getattr(user, "profile", None)
        if profile is None:
            return queryset.none()
        if profile.role == UserProfile.Role.ADMINISTRATOR:
            return queryset
        if profile.role == UserProfile.Role.TEACHER:
            return queryset.filter(assignment__teacher=profile)
        return queryset.none()

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj))
        if obj is not None and obj.status != Exam.Status.DRAFT:
            readonly.extend(
                ("title", "instructions", "assignment", "opens_at", "closes_at", "duration_minutes", "pass_mark")
            )
        return readonly

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "assignment" and not request.user.is_superuser:
            profile = getattr(request.user, "profile", None)
            if profile and profile.role == UserProfile.Role.TEACHER:
                kwargs["queryset"] = db_field.remote_field.model.objects.filter(teacher=profile)
            elif not profile or profile.role != UserProfile.Role.ADMINISTRATOR:
                kwargs["queryset"] = db_field.remote_field.model.objects.none()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user.profile
        super().save_model(request, obj, form, change)

    @admin.action(description="Publish selected draft exams")
    def publish_selected(self, request, queryset):
        published = 0
        for exam in queryset.filter(status=Exam.Status.DRAFT):
            try:
                if not exam.can_be_managed_by(request.user):
                    continue
                exam.publish()
                published += 1
            except ValidationError as exc:
                self.message_user(request, f"{exam.title}: {exc}", level=messages.ERROR)
        if published:
            self.message_user(request, f"Published {published} exam(s).", level=messages.SUCCESS)

    @admin.action(description="Close selected published exams")
    def close_selected(self, request, queryset):
        closed = 0
        for exam in queryset.filter(status=Exam.Status.PUBLISHED):
            try:
                if not exam.can_be_managed_by(request.user):
                    continue
                exam.close()
                closed += 1
            except ValidationError as exc:
                self.message_user(request, f"{exam.title}: {exc}", level=messages.ERROR)
        if closed:
            self.message_user(request, f"Closed {closed} exam(s).", level=messages.SUCCESS)
