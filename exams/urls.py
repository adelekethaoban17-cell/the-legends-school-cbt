from django.urls import path

from . import views

app_name = "exams"

urlpatterns = [
    path("student/", views.student_dashboard, name="student_dashboard"),
    path("teacher/", views.teacher_exams, name="teacher_exams"),
    path("teacher/new/", views.teacher_exam_create, name="teacher_exam_create"),
    path("teacher/<int:exam_id>/edit/", views.teacher_exam_edit, name="teacher_exam_edit"),
    path("question-bank/", views.question_bank, name="question_bank"),
    path("question-bank/import/", views.question_bank_import, name="question_bank_import"),
    path(
        "question-bank/import/template.csv",
        views.question_bank_import_template,
        name="question_bank_import_template",
    ),
    path("question-bank/new/", views.question_bank_create, name="question_bank_create"),
    path(
        "question-bank/<int:question_id>/edit/",
        views.question_bank_edit,
        name="question_bank_edit",
    ),
    path(
        "question-bank/<int:question_id>/delete/",
        views.question_bank_delete,
        name="question_bank_delete",
    ),
    path("<int:exam_id>/", views.exam_instructions, name="instructions"),
    path("<int:exam_id>/start/", views.start_attempt, name="start_attempt"),
    path("attempt/<int:attempt_id>/", views.attempt, name="attempt"),
    path(
        "attempt/<int:attempt_id>/question/<int:question_id>/answer/",
        views.save_answer,
        name="save_answer",
    ),
    path(
        "attempt/<int:attempt_id>/question/<int:question_id>/review/",
        views.mark_question_for_review,
        name="mark_question_for_review",
    ),
    path("attempt/<int:attempt_id>/submit/", views.submit_confirmation, name="submit_confirmation"),
    path("attempt/<int:attempt_id>/finish/", views.submit_attempt, name="submit_attempt"),
    path("attempt/<int:attempt_id>/timeout/", views.timeout_attempt, name="timeout_attempt"),
    path("attempt/<int:attempt_id>/complete/", views.attempt_complete, name="attempt_complete"),
]
