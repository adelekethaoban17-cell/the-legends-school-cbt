from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("student/", views.student_dashboard, name="student_dashboard"),
    path("teacher/", views.teacher_dashboard, name="teacher_dashboard"),
    path("administrator/", views.administrator_dashboard, name="administrator_dashboard"),
    path("password/", views.AccountPasswordChangeView.as_view(), name="password_change"),
    path("password/changed/", views.password_change_done, name="password_change_done"),
    path(
        "administrator/students/bulk-register/",
        views.bulk_student_registration,
        name="bulk_student_registration",
    ),
    path(
        "administrator/students/bulk-register/template.csv",
        views.bulk_student_registration_template,
        name="bulk_student_registration_template",
    ),
    path(
        "administrator/students/bulk-register/errors/<uuid:report_id>/",
        views.bulk_student_registration_error_report,
        name="bulk_student_registration_error_report",
    ),
]
