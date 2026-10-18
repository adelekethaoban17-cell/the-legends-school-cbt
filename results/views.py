import csv
from decimal import Decimal, ROUND_HALF_UP

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render

from accounts.models import UserProfile
from exams.models import Exam

from .models import Result


def _profile_for(request, role):
    if not request.user.is_active:
        raise PermissionDenied
    profile = getattr(request.user, "profile", None)
    if profile is None or profile.role != role:
        raise PermissionDenied
    return profile


@login_required(login_url="accounts:login")
def student_results(request):
    profile = _profile_for(request, UserProfile.Role.STUDENT)
    results = Result.objects.filter(
        attempt__student=profile, published_at__isnull=False
    ).select_related(
        "attempt__exam__assignment__subject",
        "attempt__exam__assignment__class_arm__level",
        "attempt__exam__assignment__term__session",
    )
    return render(request, "results/student_results.html", {"results": results})


@login_required(login_url="accounts:login")
def student_result_detail(request, result_id):
    profile = _profile_for(request, UserProfile.Role.STUDENT)
    result = get_object_or_404(
        Result.objects.select_related(
            "attempt__exam__assignment__subject",
            "attempt__exam__assignment__class_arm__level",
            "attempt__exam__assignment__term__session",
        ),
        pk=result_id,
        attempt__student=profile,
        published_at__isnull=False,
    )
    return render(request, "results/student_result_detail.html", {"result": result})


def _teacher_results(profile):
    return Result.objects.filter(
        attempt__exam__assignment__teacher=profile
    ).select_related(
        "attempt__student__user",
        "attempt__exam__assignment__subject",
        "attempt__exam__assignment__class_arm__level",
        "attempt__exam__assignment__term__session",
    )


def _csv_cell(value):
    text = "" if value is None else str(value)
    if text.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


@login_required(login_url="accounts:login")
def teacher_dashboard(request):
    profile = _profile_for(request, UserProfile.Role.TEACHER)
    exams = (
        Exam.objects.filter(assignment__teacher=profile)
        .annotate(result_count=Count("attempts__result", distinct=True))
        .select_related("assignment__subject", "assignment__class_arm__level")
    )
    return render(request, "results/teacher_dashboard.html", {"exams": exams})


@login_required(login_url="accounts:login")
def teacher_exam_summary(request, exam_id):
    profile = _profile_for(request, UserProfile.Role.TEACHER)
    exam = get_object_or_404(
        Exam.objects.select_related("assignment__subject", "assignment__class_arm__level"),
        pk=exam_id,
        assignment__teacher=profile,
    )
    results = list(_teacher_results(profile).filter(attempt__exam=exam))
    count = len(results)
    passed = sum(result.passed for result in results)
    average = (
        (sum((result.percentage for result in results), Decimal("0")) / count).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if count
        else None
    )
    summary = {
        "attempt_count": count,
        "published_count": sum(result.is_published for result in results),
        "passed_count": passed,
        "failed_count": count - passed,
        "pass_rate": (
            (Decimal(passed * 100) / Decimal(count)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if count
            else None
        ),
        "average_percentage": average,
        "highest_percentage": max((result.percentage for result in results), default=None),
        "lowest_percentage": min((result.percentage for result in results), default=None),
    }
    return render(
        request,
        "results/teacher_exam_summary.html",
        {"exam": exam, "results": results, "summary": summary},
    )


@login_required(login_url="accounts:login")
def teacher_exam_csv(request, exam_id):
    profile = _profile_for(request, UserProfile.Role.TEACHER)
    exam = get_object_or_404(Exam, pk=exam_id, assignment__teacher=profile)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="exam-{exam.pk}-results.csv"'
    writer = csv.writer(response)
    writer.writerow(
        ("Student", "Registration number", "Class", "Subject", "Exam", "Marks", "Total marks", "Percent", "Outcome", "Published")
    )
    results = _teacher_results(profile).filter(attempt__exam=exam).order_by(
        "attempt__student__user__last_name", "attempt__student__user__first_name"
    )
    for result in results:
        student = result.attempt.student
        writer.writerow(
            (
                _csv_cell(student.user.get_full_name() or student.user.username),
                _csv_cell(student.registration_number),
                _csv_cell(exam.assignment.class_arm.code),
                _csv_cell(exam.assignment.subject.name),
                _csv_cell(exam.title),
                result.marks_awarded,
                result.total_marks,
                result.percentage,
                "Pass" if result.passed else "Fail",
                "Yes" if result.is_published else "No",
            )
        )
    return response
