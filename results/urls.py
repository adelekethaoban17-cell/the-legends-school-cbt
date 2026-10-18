from django.urls import path

from . import views

app_name = "results"

urlpatterns = [
    path("student/", views.student_results, name="student_results"),
    path("student/<int:result_id>/", views.student_result_detail, name="student_result_detail"),
    path("teacher/", views.teacher_dashboard, name="teacher_dashboard"),
    path("teacher/exam/<int:exam_id>/", views.teacher_exam_summary, name="teacher_exam_summary"),
    path("teacher/exam/<int:exam_id>/csv/", views.teacher_exam_csv, name="teacher_exam_csv"),
]
