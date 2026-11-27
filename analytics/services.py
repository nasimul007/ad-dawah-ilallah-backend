"""
Read-only aggregations behind the instructor portal, the grading queue and the
institution analytics dashboard.

Everything here works on *sets of offering ids* with grouped aggregate
queries, so the number of queries does not grow with the number of offerings
or students. Models owned by apps that are built concurrently (catalog,
learning) are resolved lazily and every metric that depends on them degrades
to ``None`` when they are missing.
"""
import datetime
from collections import defaultdict

from django.apps import apps
from django.db.models import (
    Count, ExpressionWrapper, F, FloatField, Max, Q, Sum,
)
from django.db.models.functions import TruncMonth, TruncWeek
from django.utils import timezone

from academics.models import (
    Assignment, AssignmentSubmission, Attendance, ClassSession, CourseEnrollment,
    CourseInstructor, CourseOffering,
)
from accounts.scoping import is_platform_admin

# Thresholds for the at-risk flag (shared by roster + dashboard).
AT_RISK_ATTENDANCE = 75.0
AT_RISK_MISSING = 2
AT_RISK_AVG = 40.0
# Ungraded work older than this many days is shown as overdue in the queue.
GRADING_SLA_DAYS = 7

ATTENDED = ("present", "late")
ROSTER_STATUSES = ("active", "completed", "pending")


def get_model(label):
    """Model from an app built concurrently; None if it doesn't exist (yet)."""
    try:
        return apps.get_model(label)
    except (LookupError, ValueError):
        return None


def _f(value, digits=1):
    return None if value is None else round(float(value), digits)


def _pct(part, whole, digits=1):
    if not whole:
        return None
    return round(100.0 * float(part) / float(whole), digits)


# ─────────────────────────────────────────────────────────────────────────────
# Offering scoping
# ─────────────────────────────────────────────────────────────────────────────

def can_manage_courses(user):
    return is_platform_admin(user) or user.has_permission_code("COURSES_MANAGE")


def taught_offerings(user):
    """Offerings the user teaches: assigned instructor, primary educator or coordinator."""
    return CourseOffering.objects.filter(
        Q(instructors__user=user) | Q(primary_educator=user) | Q(coordinator=user)
    ).distinct()


def institution_offerings(user, institution_id=None):
    qs = CourseOffering.objects.all()
    if is_platform_admin(user):
        return qs.filter(institution_id=institution_id) if institution_id else qs
    if user.institution_id is None:
        return qs.none()
    return qs.filter(institution_id=user.institution_id)


def offerings_for(user, include_all=False):
    """Teaching scope: taught offerings, or the whole institution for course managers asking for it."""
    if include_all and can_manage_courses(user):
        return institution_offerings(user)
    return taught_offerings(user)


def can_view_offering(user, offering):
    if is_platform_admin(user):
        return True
    if offering.primary_educator_id == user.id or offering.coordinator_id == user.id:
        return True
    if CourseInstructor.objects.filter(course_offering=offering, user=user).exists():
        return True
    return user.has_permission_code("COURSES_MANAGE") and offering.institution_id == user.institution_id


def offering_label(offering):
    course = offering.course
    section = f" · {offering.section_code}" if offering.section_code else ""
    return {
        "id": offering.id,
        "course_id": course.id,
        "course_code": course.code,
        "course_title": course.title,
        "section_code": offering.section_code,
        "term": offering.academic_term.name if offering.academic_term_id else None,
        "status": offering.status,
        "mode": offering.mode,
        "label": f"{course.code} — {course.title}{section}",
    }


# ─────────────────────────────────────────────────────────────────────────────
# Grouped metrics per offering
# ─────────────────────────────────────────────────────────────────────────────

def _assignment_pct():
    return ExpressionWrapper(
        F("marks_obtained") * 100.0 / F("assignment__max_marks"), output_field=FloatField()
    )


def offering_metrics(offering_ids, now=None):
    """{offering_id: {...}} with student count, avg score, attendance, pending grading."""
    now = now or timezone.now()
    ids = list(offering_ids)
    out = {
        oid: {
            "student_count": 0, "avg_score": None, "attendance_rate": None,
            "pending_grading": 0, "missing_submissions": 0,
        }
        for oid in ids
    }
    if not ids:
        return out

    for row in (
        CourseEnrollment.objects.filter(course_offering_id__in=ids, status="active")
        .values("course_offering_id").annotate(n=Count("id"))
    ):
        out[row["course_offering_id"]]["student_count"] = row["n"]

    for row in (
        Attendance.objects.filter(class_session__course_offering_id__in=ids)
        .exclude(status="excused")
        .values("class_session__course_offering_id")
        .annotate(total=Count("id"), ok=Count("id", filter=Q(status__in=ATTENDED)))
    ):
        out[row["class_session__course_offering_id"]]["attendance_rate"] = _pct(row["ok"], row["total"])

    # Average score: graded assignment percentages + graded exam attempts, weighted by item.
    score_sum = defaultdict(float)
    score_n = defaultdict(int)
    for row in (
        AssignmentSubmission.objects.filter(
            assignment__course_offering_id__in=ids, marks_obtained__isnull=False,
            assignment__max_marks__gt=0,
        )
        .values("assignment__course_offering_id")
        .annotate(total=Sum(_assignment_pct()), n=Count("id"))
    ):
        oid = row["assignment__course_offering_id"]
        score_sum[oid] += float(row["total"] or 0)
        score_n[oid] += row["n"]

    for row in (
        AssignmentSubmission.objects.filter(
            assignment__course_offering_id__in=ids, marks_obtained__isnull=True
        ).values("assignment__course_offering_id").annotate(n=Count("id"))
    ):
        out[row["assignment__course_offering_id"]]["pending_grading"] += row["n"]

    ExamAttempt = get_model("exams.ExamAttempt")
    if ExamAttempt is not None:
        for row in (
            ExamAttempt.objects.filter(
                exam__course_offering_id__in=ids, score__isnull=False, max_score__gt=0,
            )
            .exclude(status="in_progress")
            .values("exam__course_offering_id")
            .annotate(
                total=Sum(ExpressionWrapper(F("score") * 100.0 / F("max_score"), output_field=FloatField())),
                n=Count("id"),
            )
        ):
            oid = row["exam__course_offering_id"]
            score_sum[oid] += float(row["total"] or 0)
            score_n[oid] += row["n"]
        for row in (
            ExamAttempt.objects.filter(exam__course_offering_id__in=ids, needs_review=True)
            .exclude(status="in_progress")
            .values("exam__course_offering_id").annotate(n=Count("id"))
        ):
            out[row["exam__course_offering_id"]]["pending_grading"] += row["n"]

    for oid, n in score_n.items():
        if n:
            out[oid]["avg_score"] = round(score_sum[oid] / n, 1)

    # Missing = (assignments already due × active students) − submissions to those assignments.
    due = dict(
        Assignment.objects.filter(course_offering_id__in=ids, due_at__lte=now)
        .values("course_offering_id").annotate(n=Count("id")).values_list("course_offering_id", "n")
    )
    submitted = dict(
        AssignmentSubmission.objects.filter(
            assignment__course_offering_id__in=ids, assignment__due_at__lte=now,
            student__course_enrollments__course_offering_id=F("assignment__course_offering_id"),
            student__course_enrollments__status="active",
        )
        .values("assignment__course_offering_id").annotate(n=Count("id", distinct=True))
        .values_list("assignment__course_offering_id", "n")
    )
    for oid in ids:
        expected = due.get(oid, 0) * out[oid]["student_count"]
        out[oid]["missing_submissions"] = max(0, expected - submitted.get(oid, 0))
    return out


def student_metrics(offering_ids, student_ids=None, now=None):
    """
    {(offering_id, student_id): {...}} for every enrolled student of the
    offerings: attendance %, assignments submitted / missing, average %,
    last activity and the at-risk verdict.
    """
    now = now or timezone.now()
    ids = list(offering_ids)
    if not ids:
        return {}

    enr_qs = CourseEnrollment.objects.filter(course_offering_id__in=ids, status__in=ROSTER_STATUSES)
    if student_ids is not None:
        enr_qs = enr_qs.filter(student_id__in=student_ids)
    enrollments = list(enr_qs.values("id", "course_offering_id", "student_id", "status", "enrollment_date"))
    out = {}
    for e in enrollments:
        out[(e["course_offering_id"], e["student_id"])] = {
            "enrollment_id": e["id"], "enrollment_status": e["status"],
            "enrollment_date": e["enrollment_date"],
            "attendance_rate": None, "sessions_recorded": 0, "sessions_attended": 0,
            "assignments_due": 0, "assignments_submitted": 0, "assignments_missing": 0,
            "avg_score": None, "graded_items": 0, "last_activity": None,
        }
    if not out:
        return {}
    students = {k[1] for k in out}

    for row in (
        Attendance.objects.filter(class_session__course_offering_id__in=ids, student_id__in=students)
        .exclude(status="excused")
        .values("class_session__course_offering_id", "student_id")
        .annotate(total=Count("id"), ok=Count("id", filter=Q(status__in=ATTENDED)))
    ):
        m = out.get((row["class_session__course_offering_id"], row["student_id"]))
        if m:
            m["sessions_recorded"] = row["total"]
            m["sessions_attended"] = row["ok"]
            m["attendance_rate"] = _pct(row["ok"], row["total"])

    due = dict(
        Assignment.objects.filter(course_offering_id__in=ids, due_at__lte=now)
        .values("course_offering_id").annotate(n=Count("id")).values_list("course_offering_id", "n")
    )
    score_sum = defaultdict(float)
    for row in (
        AssignmentSubmission.objects.filter(assignment__course_offering_id__in=ids, student_id__in=students)
        .values("assignment__course_offering_id", "student_id")
        .annotate(
            n=Count("id"),
            n_due=Count("id", filter=Q(assignment__due_at__lte=now)),
            graded=Count("id", filter=Q(marks_obtained__isnull=False, assignment__max_marks__gt=0)),
            pct_total=Sum(_assignment_pct(), filter=Q(marks_obtained__isnull=False, assignment__max_marks__gt=0)),
            last=Max("submitted_at"),
        )
    ):
        key = (row["assignment__course_offering_id"], row["student_id"])
        m = out.get(key)
        if not m:
            continue
        m["assignments_submitted"] = row["n"]
        m["_submitted_due"] = row["n_due"]
        m["graded_items"] += row["graded"]
        score_sum[key] += float(row["pct_total"] or 0)
        m["last_activity"] = _latest(m["last_activity"], row["last"])

    ExamAttempt = get_model("exams.ExamAttempt")
    if ExamAttempt is not None:
        graded_q = Q(score__isnull=False, max_score__gt=0) & ~Q(status="in_progress")
        for row in (
            ExamAttempt.objects.filter(exam__course_offering_id__in=ids, student_id__in=students)
            .values("exam__course_offering_id", "student_id")
            .annotate(
                graded=Count("id", filter=graded_q),
                pct_total=Sum(
                    ExpressionWrapper(F("score") * 100.0 / F("max_score"), output_field=FloatField()),
                    filter=graded_q,
                ),
                last=Max("started_at"),
                last_sub=Max("submitted_at"),
            )
        ):
            key = (row["exam__course_offering_id"], row["student_id"])
            m = out.get(key)
            if not m:
                continue
            m["graded_items"] += row["graded"]
            score_sum[key] += float(row["pct_total"] or 0)
            m["last_activity"] = _latest(m["last_activity"], row["last"], row["last_sub"])

    LessonProgress = get_model("learning.LessonProgress")
    if LessonProgress is not None:
        try:
            latest = dict(
                LessonProgress.objects.filter(user_id__in=students, completed_at__isnull=False)
                .values("user_id").annotate(last=Max("completed_at")).values_list("user_id", "last")
            )
        except Exception:  # pragma: no cover - contract drift in a concurrently built app
            latest = {}
        for (oid, sid), m in out.items():
            m["last_activity"] = _latest(m["last_activity"], latest.get(sid))

    for key, m in out.items():
        m["assignments_due"] = due.get(key[0], 0)
        m["assignments_missing"] = max(0, m["assignments_due"] - m.pop("_submitted_due", 0))
        if m["graded_items"]:
            m["avg_score"] = round(score_sum[key] / m["graded_items"], 1)
        m["risk_reasons"] = risk_reasons(m)
        m["at_risk"] = bool(m["risk_reasons"])
    return out


def risk_reasons(m):
    reasons = []
    if m["attendance_rate"] is not None and m["attendance_rate"] < AT_RISK_ATTENDANCE:
        reasons.append("low_attendance")
    if m["assignments_missing"] >= AT_RISK_MISSING:
        reasons.append("missing_work")
    if m["avg_score"] is not None and m["avg_score"] < AT_RISK_AVG:
        reasons.append("low_score")
    return reasons


def _latest(*values):
    vals = [v for v in values if v is not None]
    return max(vals) if vals else None


def next_sessions(offering_ids, today=None):
    """{offering_id: ClassSession-dict} for the next session on/after today."""
    today = today or timezone.localdate()
    rows = (
        ClassSession.objects.filter(course_offering_id__in=list(offering_ids), session_date__gte=today)
        .order_by("course_offering_id", "session_date", "start_time")
        .values("id", "course_offering_id", "session_date", "start_time", "end_time", "topic", "class_type")
    )
    out = {}
    for r in rows:
        out.setdefault(r["course_offering_id"], r)
    return out


def upcoming_deadlines(offering_ids, now=None, days=14, per_offering=3):
    now = now or timezone.now()
    horizon = now + datetime.timedelta(days=days)
    out = defaultdict(list)
    for a in (
        Assignment.objects.filter(course_offering_id__in=list(offering_ids), due_at__gt=now, due_at__lte=horizon)
        .order_by("due_at").values("id", "course_offering_id", "title", "due_at")
    ):
        out[a["course_offering_id"]].append({"type": "assignment", "id": a["id"], "title": a["title"], "due_at": a["due_at"]})
    Exam = get_model("exams.Exam")
    if Exam is not None:
        for e in (
            Exam.objects.filter(
                course_offering_id__in=list(offering_ids), status="published",
                closes_at__gt=now, closes_at__lte=horizon,
            ).order_by("closes_at").values("id", "course_offering_id", "title", "closes_at")
        ):
            out[e["course_offering_id"]].append({"type": "exam", "id": e["id"], "title": e["title"], "due_at": e["closes_at"]})
    return {k: sorted(v, key=lambda x: x["due_at"])[:per_offering] for k, v in out.items()}


# ─────────────────────────────────────────────────────────────────────────────
# Grading queue
# ─────────────────────────────────────────────────────────────────────────────

def grading_queue_items(user, offerings_qs, now=None):
    """Ungraded assignment submissions + exam attempts awaiting review, oldest first."""
    now = now or timezone.now()
    sla = now - datetime.timedelta(days=GRADING_SLA_DAYS)
    manage = can_manage_courses(user)
    may_assignments = manage or user.has_permission_code("ASSIGNMENTS_GRADE") or user.has_permission_code("ASSIGNMENTS_MANAGE")
    may_exams = manage or user.has_permission_code("EXAMS_GRADE") or user.has_permission_code("EXAM_MANAGE")
    offering_ids = list(offerings_qs.values_list("id", flat=True))
    items = []

    if may_assignments and offering_ids:
        subs = (
            AssignmentSubmission.objects.filter(
                assignment__course_offering_id__in=offering_ids, marks_obtained__isnull=True
            )
            .select_related("assignment", "student", "assignment__course_offering__course")
        )
        for s in subs:
            a = s.assignment
            course = a.course_offering.course
            items.append({
                "key": f"assignment-{s.id}",
                "type": "assignment",
                "id": s.id,
                "parent_id": a.id,
                "title": a.title,
                "student": {"id": s.student_id, "name": s.student.full_name or s.student.username},
                "offering": {"id": a.course_offering_id, "label": f"{course.code} — {course.title}"},
                "submitted_at": s.submitted_at,
                "due_at": a.due_at,
                "late": bool(s.submitted_at and a.due_at and s.submitted_at > a.due_at),
                "overdue": bool(s.submitted_at and s.submitted_at < sla),
                "max_marks": _f(a.max_marks, 2),
                "url": f"/gradebook/assignments/{a.id}?submission={s.id}",
            })

    ExamAttempt = get_model("exams.ExamAttempt")
    if may_exams and offering_ids and ExamAttempt is not None:
        attempts = (
            ExamAttempt.objects.filter(exam__course_offering_id__in=offering_ids, needs_review=True)
            .exclude(status="in_progress")
            .select_related("exam", "student", "exam__course_offering__course")
        )
        for at in attempts:
            exam = at.exam
            course = exam.course_offering.course
            submitted = at.submitted_at or at.started_at
            items.append({
                "key": f"exam-{at.id}",
                "type": "exam",
                "id": at.id,
                "parent_id": exam.id,
                "title": exam.title,
                "student": {"id": at.student_id, "name": at.student.full_name or at.student.username},
                "offering": {"id": exam.course_offering_id, "label": f"{course.code} — {course.title}"},
                "submitted_at": submitted,
                "due_at": exam.closes_at,
                "late": False,
                "overdue": bool(submitted and submitted < sla),
                "max_marks": _f(exam.total_marks, 2),
                "url": f"/exam-builder/{exam.id}/responses/{at.id}",
            })

    far_future = timezone.now() + datetime.timedelta(days=36500)
    items.sort(key=lambda i: (i["submitted_at"] or far_future, i["key"]))
    return items


# ─────────────────────────────────────────────────────────────────────────────
# Institution dashboard helpers
# ─────────────────────────────────────────────────────────────────────────────

def week_buckets(start_date, end_date):
    """Mondays covering [start_date, end_date]."""
    monday = start_date - datetime.timedelta(days=start_date.weekday())
    out = []
    while monday <= end_date:
        out.append(monday)
        monday += datetime.timedelta(days=7)
    return out


def month_starts(end_date, months):
    first = end_date.replace(day=1)
    out = []
    for _ in range(months):
        out.append(first)
        first = (first - datetime.timedelta(days=1)).replace(day=1)
    return list(reversed(out))


def _as_date(value):
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value)
        return value.date()
    return value


def enrollments_per_week(enrollment_qs, start, end):
    counts = {
        _as_date(r["w"]): r["n"]
        for r in enrollment_qs.filter(created_at__gte=start, created_at__lt=end)
        .annotate(w=TruncWeek("created_at")).values("w").annotate(n=Count("id"))
    }
    return [{"week": w, "count": counts.get(w, 0)} for w in week_buckets(_as_date(start), _as_date(end))]


def attendance_per_week(attendance_qs, start_date, end_date):
    rows = (
        attendance_qs.filter(class_session__session_date__gte=start_date, class_session__session_date__lte=end_date)
        .exclude(status="excused")
        .annotate(w=TruncWeek("class_session__session_date")).values("w")
        .annotate(total=Count("id"), ok=Count("id", filter=Q(status__in=ATTENDED)))
    )
    by_week = {_as_date(r["w"]): _pct(r["ok"], r["total"]) for r in rows}
    return [{"week": w, "rate": by_week.get(w)} for w in week_buckets(start_date, end_date)]


def revenue_per_month(payment_qs, end_date, months=6):
    starts = month_starts(end_date, months)
    rows = (
        payment_qs.filter(status="verified", verified_at__date__gte=starts[0])
        .annotate(m=TruncMonth("verified_at")).values("m").annotate(total=Sum("amount"))
    )
    by_month = {_as_date(r["m"]).replace(day=1): float(r["total"] or 0) for r in rows}
    return [{"month": m, "amount": by_month.get(m, 0.0)} for m in starts]


def health_status(m):
    """good / watch / critical from an offering_metrics row."""
    flags = 0
    if m["attendance_rate"] is not None and m["attendance_rate"] < AT_RISK_ATTENDANCE:
        flags += 1
    if m["avg_score"] is not None and m["avg_score"] < 50:
        flags += 1
    if m["student_count"] and m["missing_submissions"] / max(1, m["student_count"]) >= 1:
        flags += 1
    if m["pending_grading"] >= 20:
        flags += 1
    return "critical" if flags >= 2 else "watch" if flags == 1 else "good"

