"""Access rules, progress math, eligibility and certificate issuing."""
import datetime

from django.db import transaction
from django.db.models import Count, F, Max, Q
from django.utils import timezone

from accounts.scoping import is_platform_admin
from courses.models import CourseContent

from .models import Certificate, LearningActivity, LessonProgress

AUTO_COMPLETE_PERCENT = 90
MAX_HEARTBEAT_DELTA = 120  # seconds credited per heartbeat, at most
CERTIFICATES_PERMISSION = "CERTIFICATES_MANAGE"
COURSES_MANAGE_PERMISSION = "COURSES_MANAGE"


# ── Access ───────────────────────────────────────────────────────────────────

def active_course_ids(user):
    from academics.models import CourseEnrollment

    return set(
        CourseEnrollment.objects.filter(student=user, status="active").values_list(
            "course_offering__course_id", flat=True
        )
    )


def can_manage_course(user, course) -> bool:
    if is_platform_admin(user):
        return True
    return (
        user.has_permission_code(COURSES_MANAGE_PERMISSION)
        and user.institution_id is not None
        and course.institution_id == user.institution_id
    )


def teaches_course(user, course) -> bool:
    from academics.models import CourseInstructor

    return (
        course.instructors.filter(pk=user.pk).exists()
        or CourseInstructor.objects.filter(user=user, course_offering__course=course).exists()
    )


def course_access(user, course):
    """
    'full'    - actively enrolled, or manages the course (staff preview)
    'preview' - only the course's free lessons (published course)
    None      - no access
    """
    if course.id in active_course_ids(user) or can_manage_course(user, course) or teaches_course(user, course):
        return "full"
    if course.is_published and CourseContent.objects.filter(module__course=course, is_free=True).exists():
        return "preview"
    return None


def accessible_contents(user):
    """Lessons the user may open: enrolled courses + free previews of published courses."""
    qs = CourseContent.objects.select_related("module__course")
    if is_platform_admin(user):
        return qs
    q = Q(module__course_id__in=active_course_ids(user)) | Q(is_free=True, module__course__is_published=True)
    if user.has_permission_code(COURSES_MANAGE_PERMISSION) and user.institution_id:
        q |= Q(module__course__institution_id=user.institution_id)
    return qs.filter(q)


def course_contents(course_id):
    return list(
        CourseContent.objects.filter(module__course_id=course_id)
        .select_related("module")
        .order_by("module__order", "module__id", "order", "id")
    )


# ── Progress ─────────────────────────────────────────────────────────────────

def _record_activity(user, seconds=0, completed=0):
    if not seconds and not completed:
        return
    today = timezone.localdate()
    row, _ = LearningActivity.objects.get_or_create(user=user, date=today)
    LearningActivity.objects.filter(pk=row.pk).update(
        seconds=F("seconds") + seconds, lessons_completed=F("lessons_completed") + completed
    )


def _mark_completed(progress):
    progress.status = LessonProgress.STATUS_COMPLETED
    progress.progress_percent = 100
    if progress.completed_at is None:
        progress.completed_at = timezone.now()


@transaction.atomic
def record_heartbeat(user, content, position=None, duration=None, delta=None, percent=None):
    """
    Upsert progress from a player heartbeat. Percent never goes down; the
    lesson auto-completes at AUTO_COMPLETE_PERCENT. `delta` (seconds watched
    since the last beat) is capped so a forged value can't inflate stats.
    """
    progress, _ = LessonProgress.objects.select_for_update().get_or_create(user=user, content=content)
    was_complete = progress.status == LessonProgress.STATUS_COMPLETED

    if duration:
        progress.duration_seconds = int(duration)
    if position is not None:
        progress.last_position_seconds = max(0, int(position))

    computed = None
    if percent is not None:
        computed = int(percent)
    elif position is not None and progress.duration_seconds:
        computed = int(round(100 * min(position, progress.duration_seconds) / progress.duration_seconds))
    if computed is not None:
        progress.progress_percent = max(progress.progress_percent, max(0, min(100, computed)))

    credited = max(0, min(int(delta or 0), MAX_HEARTBEAT_DELTA))
    progress.time_spent_seconds += credited

    if progress.progress_percent >= AUTO_COMPLETE_PERCENT:
        _mark_completed(progress)
    elif progress.status == LessonProgress.STATUS_NOT_STARTED:
        progress.status = LessonProgress.STATUS_IN_PROGRESS
    progress.save()

    _record_activity(user, credited, int(not was_complete and progress.status == LessonProgress.STATUS_COMPLETED))
    return progress


@transaction.atomic
def set_completion(user, content, completed: bool):
    progress, _ = LessonProgress.objects.select_for_update().get_or_create(user=user, content=content)
    was_complete = progress.status == LessonProgress.STATUS_COMPLETED
    if completed:
        _mark_completed(progress)
    else:
        progress.status = LessonProgress.STATUS_IN_PROGRESS
        progress.completed_at = None
        progress.progress_percent = min(progress.progress_percent, AUTO_COMPLETE_PERCENT - 1)
    progress.save()
    if completed and not was_complete:
        _record_activity(user, completed=1)
    return progress


def course_summary(user, course, contents=None):
    """Completion figures for one course. `contents` may be pre-fetched (ordered)."""
    contents = contents if contents is not None else course_contents(course.id)
    ids = [c.id for c in contents]
    progress = {
        p.content_id: p for p in LessonProgress.objects.filter(user=user, content_id__in=ids)
    }
    total = len(ids)
    completed = sum(1 for p in progress.values() if p.status == LessonProgress.STATUS_COMPLETED)
    last = max((p.updated_at for p in progress.values()), default=None)

    # Resume point: the most recently touched unfinished lesson, otherwise
    # the first unfinished lesson in course order.
    next_lesson = None
    touched = sorted(
        (p for p in progress.values() if p.status != LessonProgress.STATUS_COMPLETED),
        key=lambda p: p.updated_at,
        reverse=True,
    )
    if touched:
        next_lesson = next(c for c in contents if c.id == touched[0].content_id)
    else:
        next_lesson = next(
            (c for c in contents if getattr(progress.get(c.id), "status", None) != LessonProgress.STATUS_COMPLETED),
            None,
        )

    return {
        "total_lessons": total,
        "completed_lessons": completed,
        "percent": round(100 * completed / total) if total else 0,
        "last_activity": last,
        "next_lesson": (
            {
                "id": next_lesson.id,
                "title": next_lesson.title,
                "content_type": next_lesson.content_type,
                "module_id": next_lesson.module_id,
                "position_seconds": getattr(progress.get(next_lesson.id), "last_position_seconds", 0),
            }
            if next_lesson
            else None
        ),
        "_progress": progress,
    }


def completion_percent(user, course_id) -> int:
    total = CourseContent.objects.filter(module__course_id=course_id).count()
    if not total:
        return 0
    done = LessonProgress.objects.filter(
        user=user, content__module__course_id=course_id, status=LessonProgress.STATUS_COMPLETED
    ).count()
    return round(100 * done / total)


def learning_stats(user):
    today = timezone.localdate()
    days = set(
        LearningActivity.objects.filter(user=user, date__gte=today - datetime.timedelta(days=366)).values_list(
            "date", flat=True
        )
    )
    # A streak survives until the end of today even if today has no activity yet.
    cursor = today if today in days else today - datetime.timedelta(days=1)
    streak = 0
    while cursor in days:
        streak += 1
        cursor -= datetime.timedelta(days=1)

    week_start = today - datetime.timedelta(days=6)
    rows = {
        r.date: r
        for r in LearningActivity.objects.filter(user=user, date__gte=week_start)
    }
    week = [
        {
            "date": (week_start + datetime.timedelta(days=i)).isoformat(),
            "seconds": rows[week_start + datetime.timedelta(days=i)].seconds
            if (week_start + datetime.timedelta(days=i)) in rows
            else 0,
        }
        for i in range(7)
    ]
    totals = LessonProgress.objects.filter(user=user)
    return {
        "streak_days": streak,
        "active_today": today in days,
        "week_seconds": sum(d["seconds"] for d in week),
        "week": week,
        "total_seconds": sum(totals.values_list("time_spent_seconds", flat=True)),
        "lessons_completed": totals.filter(status=LessonProgress.STATUS_COMPLETED).count(),
        "last_activity": totals.aggregate(m=Max("updated_at"))["m"],
    }


# ── Certificates ─────────────────────────────────────────────────────────────

def can_manage_certificates(user) -> bool:
    return is_platform_admin(user) or user.has_permission_code(CERTIFICATES_PERMISSION)


def published_result(enrollment):
    from academics.models import CourseResult

    return CourseResult.objects.filter(enrollment=enrollment, published_at__isnull=False).first()


def _decide(enrollment, percent, result):
    """
    A published course result decides when there is one (pass -> eligible);
    otherwise finishing every lesson makes the learner eligible.
    """
    if result is not None:
        eligible = result.result_status == "pass"
        reason = "passed" if eligible else "result_not_passed"
    else:
        eligible = percent >= 100
        reason = "completed" if eligible else "incomplete"
    if enrollment.status not in ("active", "completed"):
        eligible, reason = False, "enrollment_inactive"
    return {"eligible": eligible, "reason": reason, "completion_percent": percent, "result": result}


def eligibility(enrollment):
    percent = completion_percent(enrollment.student, enrollment.course_offering.course_id)
    return _decide(enrollment, percent, published_result(enrollment))


def bulk_eligibility(enrollments):
    """Eligibility for many enrollments with a constant number of queries. Returns {enrollment_id: info}."""
    from academics.models import CourseResult

    enrollments = list(enrollments)
    if not enrollments:
        return {}
    course_ids = {e.course_offering.course_id for e in enrollments}
    totals = dict(
        CourseContent.objects.filter(module__course_id__in=course_ids)
        .values("module__course_id")
        .annotate(n=Count("id"))
        .values_list("module__course_id", "n")
    )
    done = {
        (row["user"], row["content__module__course_id"]): row["n"]
        for row in LessonProgress.objects.filter(
            user_id__in={e.student_id for e in enrollments},
            content__module__course_id__in=course_ids,
            status=LessonProgress.STATUS_COMPLETED,
        )
        .values("user", "content__module__course_id")
        .annotate(n=Count("id"))
    }
    results = {
        r.enrollment_id: r
        for r in CourseResult.objects.filter(enrollment__in=enrollments, published_at__isnull=False)
    }
    out = {}
    for e in enrollments:
        cid = e.course_offering.course_id
        total = totals.get(cid, 0)
        percent = round(100 * done.get((e.student_id, cid), 0) / total) if total else 0
        out[e.id] = _decide(e, percent, results.get(e.id))
    return out


@transaction.atomic
def issue_certificate(enrollment, issued_by, info=None):
    """Create (or restore and refresh) the certificate for an enrollment. Returns (cert, created)."""
    info = info or eligibility(enrollment)
    offering = enrollment.course_offering
    course = offering.course
    institution = offering.institution
    result = info["result"]
    snapshot = {
        "student": enrollment.student,
        "institution": institution,
        "student_name": enrollment.student.full_name or enrollment.student.username,
        "course_title": course.title,
        "course_code": course.code or "",
        "institution_name": getattr(institution, "name", "") or "",
        "term_name": getattr(offering.academic_term, "name", "") or "",
        "grade": result.grade if result is not None else "",
        "completion_percent": info["completion_percent"],
        "issued_by": issued_by,
    }
    cert = Certificate.objects.select_for_update().filter(enrollment=enrollment).first()
    if cert is None:
        cert = Certificate.objects.create(enrollment=enrollment, issue_date=timezone.localdate(), **snapshot)
        return cert, True
    if cert.is_revoked:
        for k, v in snapshot.items():
            setattr(cert, k, v)
        cert.is_revoked = False
        cert.revoked_at = None
        cert.revoked_by = None
        cert.revoked_reason = ""
        cert.issue_date = timezone.localdate()
        cert.save()
        return cert, True
    return cert, False
