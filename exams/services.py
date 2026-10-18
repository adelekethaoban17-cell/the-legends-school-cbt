from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone

from academics.models import StudentEnrollment

from .models import Exam, ExamAttempt


def has_active_enrollment(profile, exam):
    return StudentEnrollment.objects.filter(
        student=profile,
        class_arm=exam.assignment.class_arm,
        term=exam.assignment.term,
        status=StudentEnrollment.Status.ACTIVE,
    ).exists()


def can_start_exam(profile, exam, now=None):
    now = now or timezone.now()
    return (
        profile.role == profile.Role.STUDENT
        and exam.status == Exam.Status.PUBLISHED
        and exam.opens_at <= now < exam.closes_at
        and has_active_enrollment(profile, exam)
    )


def eligible_exams_for(profile, now=None):
    """Return live, published exams the student may take or resume."""
    now = now or timezone.now()
    enrollment = StudentEnrollment.objects.filter(
        student=profile,
        class_arm=OuterRef("assignment__class_arm"),
        term=OuterRef("assignment__term"),
        status=StudentEnrollment.Status.ACTIVE,
    )
    attempt = ExamAttempt.objects.filter(exam=OuterRef("pk"), student=profile)
    return (
        Exam.objects.annotate(
            student_is_enrolled=Exists(enrollment),
            student_attempt_id=Subquery(attempt.values("pk")[:1]),
            student_attempt_status=Subquery(attempt.values("status")[:1]),
            student_attempt_deadline=Subquery(attempt.values("deadline_at")[:1]),
        )
        .filter(
            status=Exam.Status.PUBLISHED,
            opens_at__lte=now,
            closes_at__gt=now,
            student_is_enrolled=True,
        )
        .filter(
            Q(student_attempt_id__isnull=True)
            | Q(
                student_attempt_status=ExamAttempt.Status.IN_PROGRESS,
                student_attempt_deadline__gt=now,
            )
        )
        .select_related(
            "assignment__class_arm__level", "assignment__subject", "assignment__term__session"
        )
    )


def student_dashboard_data(profile, now=None):
    """Build enrollment, exam, and released-result data for the student home page."""
    now = now or timezone.now()
    enrollments = StudentEnrollment.objects.filter(
        student=profile,
        status=StudentEnrollment.Status.ACTIVE,
    ).select_related("class_arm__level", "term__session")
    enrolled_pairs = Q()
    for enrollment in enrollments:
        enrolled_pairs |= Q(
            assignment__class_arm=enrollment.class_arm,
            assignment__term=enrollment.term,
        )
    upcoming = Exam.objects.none()
    if enrollments.exists():
        upcoming = (
            Exam.objects.filter(enrolled_pairs, status=Exam.Status.PUBLISHED, opens_at__gt=now)
            .exclude(attempts__student=profile)
            .select_related(
                "assignment__class_arm__level",
                "assignment__subject",
                "assignment__term__session",
            )
            .order_by("opens_at")
        )
    from results.models import Result

    recent_results = (
        Result.objects.filter(attempt__student=profile, published_at__isnull=False)
        .select_related("attempt__exam__assignment__subject")
        .order_by("-published_at")[:5]
    )
    recent_attempts = (
        ExamAttempt.objects.filter(
            student=profile,
            status__in=(
                ExamAttempt.Status.SUBMITTED,
                ExamAttempt.Status.EXPIRED,
                ExamAttempt.Status.REVOKED,
            ),
        )
        .select_related("exam__assignment__subject", "exam__assignment__class_arm__level")
        .order_by("-submitted_at")[:5]
    )
    available = eligible_exams_for(profile, now)
    return {
        "enrollments": enrollments,
        "exams": available,
        "upcoming_exams": upcoming,
        "recent_results": recent_results,
        "recent_attempts": recent_attempts,
        "dashboard_counts": {
            "enrollments": enrollments.count(),
            "available": available.count(),
            "upcoming": upcoming.count(),
            "completed": recent_attempts.count(),
            "results": recent_results.count(),
        },
    }
