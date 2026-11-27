"""
Gradebook computation. Everything is derived on the fly from the source
models (academics assignments/assessments, exams attempts).

GRADED ITEMS per course offering
  - assignments  (academics.Assignment / AssignmentSubmission, late penalty applied)
  - exams        (exams.Exam, published or closed; best graded ExamAttempt)
  - assessments  (academics.Assessment / AssessmentResult)

ITEM STATUS for a student
  graded    marks are known (and, for exams, released to students)
  pending   handed in / sat, waiting for marks or for results release
  late      assignment handed in after the due time, not graded yet
  returned  assignment returned for revision (waiting for the student)
  missing   due time passed and nothing was handed in (counts as 0%)
  upcoming  not due yet

COURSE TOTAL RULE (documented for the UI)
  1. Items with a `weight_percent` (exams, assessments) count with that weight.
  2. Items without a weight share whatever is left of 100% equally
     (100 - sum of explicit weights, if positive). If no item in the offering
     has a weight, every item weighs the same (plain average of percentages).
  3. The total is the weighted average over items that are graded or
     missing (missing = 0%) — i.e. the "current grade" so far.
     `completed_weight` says how much of the course weight is already counted.

LETTER SCALE (UGC Bangladesh uniform grading, 4.00 scale)
  80+ A+ 4.00 | 75 A 3.75 | 70 A- 3.50 | 65 B+ 3.25 | 60 B 3.00 | 55 B- 2.75
  50 C+ 2.50 | 45 C 2.25 | 40 D 2.00 | <40 F 0.00   (pass mark 40%)

EXAM VISIBILITY for students: a score is shown only when the attempt is
graded and results are released (results_published, or "immediate", or
"after_close" once the exam closed). Unreleased exam results count as
"pending" for students and are excluded from class averages, ranks and
leaderboards; staff always see the real score.
"""
import datetime
from dataclasses import dataclass, field

from django.utils import timezone

from academics.models import (
    Assessment, AssessmentResult, Assignment, AssignmentSubmission, Attendance,
    CourseEnrollment, CourseInstructor, CourseOffering,
)

GRADE_SCALE = (
    (80, "A+", 4.00), (75, "A", 3.75), (70, "A-", 3.50), (65, "B+", 3.25),
    (60, "B", 3.00), (55, "B-", 2.75), (50, "C+", 2.50), (45, "C", 2.25),
    (40, "D", 2.00), (0, "F", 0.00),
)
PASS_PERCENT = 40
COUNTED_ENROLLMENT_STATUSES = ("active", "completed")

# Leaderboard scoring (kept transparent; returned with every row).
POINTS_PER_PERCENT = 0.1      # 100% on an item = 10 points
ON_TIME_BONUS = 1.0           # per assignment handed in by the due time
ATTENDANCE_BONUS_MAX = 10.0   # attendance rate x 10 (present = 1, late = 0.5)


def letter_for(percent):
    if percent is None:
        return None, None
    for floor, letter, gp in GRADE_SCALE:
        if percent >= floor:
            return letter, gp
    return "F", 0.0


def _r(value, places=2):
    return None if value is None else round(float(value), places)


# ─── access helpers ────────────────────────────────────────────────────────

def is_platform_admin(user):
    return bool(user.is_superuser or getattr(user, "is_super_admin", False))


def teaches(user, offering):
    if offering.primary_educator_id == user.pk or offering.coordinator_id == user.pk:
        return True
    return CourseInstructor.objects.filter(course_offering=offering, user=user).exists()


def can_view_offering_gradebook(user, offering):
    """Platform admins; same-institution staff who teach the offering or
    have institution-wide oversight (ANALYTICS_VIEW)."""
    if is_platform_admin(user):
        return True
    if offering.institution_id != user.institution_id or not user.has_permission_code("COURSES_VIEW"):
        return False
    return user.has_permission_code("ANALYTICS_VIEW") or teaches(user, offering)


def can_grade_offering(user, offering):
    """Grading mirrors academics: assigned instructors (and platform admins)."""
    if is_platform_admin(user):
        return True
    if offering.institution_id != user.institution_id:
        return False
    if not (user.has_permission_code("ASSIGNMENTS_GRADE") or user.has_permission_code("COURSES_MANAGE")):
        return False
    return teaches(user, offering)


# ─── items & cells ─────────────────────────────────────────────────────────

@dataclass
class Item:
    key: str
    kind: str
    id: int
    offering_id: int
    title: str
    subtype: str
    max_marks: float
    weight: float | None
    due: object  # datetime | date | None
    extra: dict = field(default_factory=dict)
    effective_weight: float = 0.0

    def sort_value(self):
        d = self.due
        if d is None:
            return datetime.datetime.max.replace(tzinfo=datetime.timezone.utc)
        if isinstance(d, datetime.datetime):
            return d
        return timezone.make_aware(datetime.datetime.combine(d, datetime.time(23, 59)))

    def as_dict(self):
        due = self.due.isoformat() if self.due is not None else None
        return {
            "key": self.key, "kind": self.kind, "id": self.id, "offering_id": self.offering_id,
            "title": self.title, "subtype": self.subtype, "max_marks": _r(self.max_marks),
            "weight_percent": _r(self.weight), "effective_weight": _r(self.effective_weight),
            "due": due, **self.extra,
        }


@dataclass
class Cell:
    status: str
    score: float | None = None
    raw_score: float | None = None
    percent: float | None = None
    is_late: bool = False
    submitted_at: object = None
    graded_at: object = None
    feedback: str = ""
    submission_id: int | None = None
    released: bool = True
    dated: object = None  # when the mark was earned (leaderboard periods)

    @property
    def counts(self):
        return self.status in ("graded", "missing")

    def as_dict(self):
        iso = lambda v: v.isoformat() if v is not None else None  # noqa: E731
        return {
            "status": self.status, "score": _r(self.score), "raw_score": _r(self.raw_score),
            "percent": _r(self.percent, 1), "is_late": self.is_late,
            "submitted_at": iso(self.submitted_at), "graded_at": iso(self.graded_at),
            "feedback": self.feedback or "", "submission_id": self.submission_id,
            "released": self.released,
        }


def exam_results_released(exam, now=None):
    from exams.models import Exam

    now = now or timezone.now()
    if exam.results_published:
        return True
    if exam.results_visibility == Exam.RESULTS_IMMEDIATE:
        return True
    if exam.results_visibility == Exam.RESULTS_AFTER_CLOSE:
        return exam.status == Exam.STATUS_CLOSED or (exam.closes_at is not None and exam.closes_at <= now)
    return False


def apply_weights(items):
    explicit = [i for i in items if i.weight]
    rest = [i for i in items if not i.weight]
    if not explicit:
        for i in items:
            i.effective_weight = 1.0
        return
    total = sum(float(i.weight) for i in explicit)
    for i in explicit:
        i.effective_weight = float(i.weight)
    remainder = max(0.0, 100.0 - total)
    share = remainder / len(rest) if rest else 0.0
    for i in rest:
        i.effective_weight = share


def load_items(offering_ids, now=None):
    """{offering_id: [Item, ...]} sorted by due date, with weights applied."""
    from exams.models import Exam

    now = now or timezone.now()
    by_offering = {oid: [] for oid in offering_ids}
    for a in Assignment.objects.filter(course_offering_id__in=offering_ids):
        by_offering[a.course_offering_id].append(Item(
            key=f"assignment:{a.pk}", kind="assignment", id=a.pk, offering_id=a.course_offering_id,
            title=a.title, subtype=a.type, max_marks=float(a.max_marks), weight=None, due=a.due_at,
            extra={
                "allow_late_submission": a.allow_late_submission,
                "late_penalty_percent": _r(a.late_penalty_percent),
            },
        ))
    exams = Exam.objects.filter(
        course_offering_id__in=offering_ids, status__in=[Exam.STATUS_PUBLISHED, Exam.STATUS_CLOSED]
    )
    for e in exams:
        by_offering[e.course_offering_id].append(Item(
            key=f"exam:{e.pk}", kind="exam", id=e.pk, offering_id=e.course_offering_id,
            title=e.title, subtype="exam", max_marks=float(e.total_marks or 0),
            weight=float(e.weight_percent) if e.weight_percent else None, due=e.closes_at,
            extra={
                "results_released": exam_results_released(e, now),
                "closed": e.status == Exam.STATUS_CLOSED or (e.closes_at is not None and e.closes_at <= now),
                "opens_at": e.opens_at.isoformat() if e.opens_at else None,
            },
        ))
    for s in Assessment.objects.filter(course_offering_id__in=offering_ids):
        by_offering[s.course_offering_id].append(Item(
            key=f"assessment:{s.pk}", kind="assessment", id=s.pk, offering_id=s.course_offering_id,
            title=s.title, subtype=s.type, max_marks=float(s.max_marks),
            weight=float(s.weight_percent) if s.weight_percent else None, due=s.assessment_date,
        ))
    for items in by_offering.values():
        items.sort(key=lambda i: (i.sort_value(), i.kind, i.id))
        apply_weights(items)
    return by_offering


def _final_marks(sub, assignment_extra, due):
    raw = float(sub.marks_obtained)
    late = bool(due and sub.submitted_at and sub.submitted_at > due)
    penalty = assignment_extra.get("late_penalty_percent") or 0
    final = raw * (100 - penalty) / 100 if late and penalty else raw
    return raw, round(final, 2), late


def load_cells(items_by_offering, student_ids, *, staff_view=False, now=None):
    """{(student_id, item_key): Cell} for every student x item of the offerings."""
    from exams.models import ExamAttempt

    now = now or timezone.now()
    today = timezone.localdate()
    student_ids = list(student_ids)
    all_items = [i for items in items_by_offering.values() for i in items]
    cells = {}

    assignment_ids = [i.id for i in all_items if i.kind == "assignment"]
    exam_ids = [i.id for i in all_items if i.kind == "exam"]
    assessment_ids = [i.id for i in all_items if i.kind == "assessment"]

    subs = {}
    for s in AssignmentSubmission.objects.filter(
        assignment_id__in=assignment_ids, student_id__in=student_ids
    ).select_related("revision_request"):
        subs[(s.student_id, s.assignment_id)] = s

    attempts = {}
    for at in ExamAttempt.objects.filter(exam_id__in=exam_ids, student_id__in=student_ids).exclude(
        status=ExamAttempt.STATUS_IN_PROGRESS
    ):
        attempts.setdefault((at.student_id, at.exam_id), []).append(at)

    results = {}
    for r in AssessmentResult.objects.filter(
        assessment_id__in=assessment_ids, enrollment__student_id__in=student_ids
    ).select_related("enrollment"):
        results[(r.enrollment.student_id, r.assessment_id)] = r

    for sid in student_ids:
        for item in all_items:
            if item.kind == "assignment":
                cell = _assignment_cell(item, subs.get((sid, item.id)), now)
            elif item.kind == "exam":
                cell = _exam_cell(item, attempts.get((sid, item.id), []), staff_view)
            else:
                cell = _assessment_cell(item, results.get((sid, item.id)), today)
            cells[(sid, item.key)] = cell
    return cells


def _assignment_cell(item, sub, now):
    if sub is None:
        if item.due and item.due < now:
            return Cell(status="missing", score=0.0, percent=0.0, dated=item.due)
        return Cell(status="upcoming")
    is_late = bool(item.due and sub.submitted_at and sub.submitted_at > item.due)
    base = dict(
        is_late=is_late, submitted_at=sub.submitted_at, feedback=sub.feedback or "",
        submission_id=sub.pk, graded_at=sub.graded_at, dated=sub.graded_at or sub.submitted_at,
    )
    rev = getattr(sub, "revision_request", None) if hasattr(sub, "revision_request") else None
    if rev is not None and rev.is_open:
        return Cell(status="returned", **base)
    if sub.marks_obtained is None:
        return Cell(status="late" if is_late else "pending", **base)
    raw, final, _ = _final_marks(sub, item.extra, item.due)
    pct = final / item.max_marks * 100 if item.max_marks else None
    return Cell(status="graded", score=final, raw_score=raw, percent=pct, **base)


def _exam_cell(item, attempts, staff_view):
    released = bool(item.extra.get("results_released"))
    graded = [a for a in attempts if a.status == "graded" and a.score is not None]
    if graded:
        best = max(graded, key=lambda a: (a.percent or 0, a.submitted_at or a.started_at))
        if released or staff_view:
            max_score = float(best.max_score or item.max_marks or 0)
            pct = float(best.score) / max_score * 100 if max_score else None
            return Cell(
                status="graded", score=float(best.score), raw_score=float(best.score), percent=pct,
                submitted_at=best.submitted_at, graded_at=best.graded_at,
                feedback=best.feedback if (released or staff_view) else "",
                released=released, dated=best.submitted_at or best.started_at,
            )
        return Cell(status="pending", submitted_at=best.submitted_at, released=False)
    if attempts:
        latest = max(attempts, key=lambda a: a.started_at)
        return Cell(status="pending", submitted_at=latest.submitted_at, released=released)
    if item.extra.get("closed"):
        return Cell(status="missing", score=0.0, percent=0.0, released=released, dated=item.due)
    return Cell(status="upcoming", released=released)


def _assessment_cell(item, result, today):
    if result is not None:
        score = float(result.marks_obtained)
        pct = score / item.max_marks * 100 if item.max_marks else None
        dated = timezone.make_aware(datetime.datetime.combine(item.due, datetime.time(12, 0)))
        return Cell(
            status="graded", score=score, raw_score=score, percent=pct,
            feedback=result.remarks or "", graded_at=result.created_at, dated=dated,
        )
    if item.due and item.due <= today:
        return Cell(status="pending")
    return Cell(status="upcoming")


def course_total(items, cell_for):
    """Weighted current total for one student. `cell_for(item) -> Cell`."""
    counted_w = 0.0
    acc = 0.0
    counts = {"graded": 0, "pending": 0, "late": 0, "returned": 0, "missing": 0, "upcoming": 0}
    total_w = sum(i.effective_weight for i in items)
    for item in items:
        cell = cell_for(item)
        counts[cell.status] = counts.get(cell.status, 0) + 1
        if cell.counts and cell.percent is not None and item.effective_weight > 0:
            counted_w += item.effective_weight
            acc += cell.percent * item.effective_weight
    percent = acc / counted_w if counted_w else None
    letter, gp = letter_for(percent)
    return {
        "percent": _r(percent, 1),
        "letter": letter,
        "grade_point": gp,
        "completed_weight": _r(counted_w / total_w * 100 if total_w else 0, 1),
        "counts": counts,
    }


def competition_rank(scored):
    """[(key, score)] -> {key: rank}; 1,2,2,4 style. None scores are unranked."""
    ordered = sorted((s for s in scored if s[1] is not None), key=lambda s: -s[1])
    ranks = {}
    prev = None
    for idx, (key, score) in enumerate(ordered, start=1):
        if prev is None or score != prev[1]:
            prev = (idx, score)
        ranks[key] = prev[0]
    return ranks


def offering_students(offering_ids):
    """{offering_id: [User]} for counted enrollments."""
    out = {oid: [] for oid in offering_ids}
    for e in CourseEnrollment.objects.filter(
        course_offering_id__in=offering_ids, status__in=COUNTED_ENROLLMENT_STATUSES
    ).select_related("student").order_by("student__full_name"):
        out[e.course_offering_id].append(e.student)
    return out


# ─── staff matrix ──────────────────────────────────────────────────────────

def offering_matrix(offering, *, staff_view=True):
    now = timezone.now()
    items = load_items([offering.pk], now)[offering.pk]
    students = offering_students([offering.pk])[offering.pk]
    cells = load_cells({offering.pk: items}, [s.pk for s in students], staff_view=staff_view, now=now)

    rows = []
    for s in students:
        total = course_total(items, lambda i, sid=s.pk: cells[(sid, i.key)])
        rows.append({
            "student": {"id": s.pk, "full_name": s.full_name, "username": s.username,
                        "profile_photo": s.profile_photo},
            "cells": {i.key: cells[(s.pk, i.key)].as_dict() for i in items},
            "total": total,
            "missing": total["counts"]["missing"],
        })
    ranks = competition_rank([(r["student"]["id"], r["total"]["percent"]) for r in rows])
    for r in rows:
        r["rank"] = ranks.get(r["student"]["id"])

    columns = []
    for i in items:
        col_cells = [cells[(s.pk, i.key)] for s in students]
        graded = [c.percent for c in col_cells if c.status == "graded" and c.percent is not None]
        columns.append({
            **i.as_dict(),
            "stats": {
                "average_percent": _r(sum(graded) / len(graded), 1) if graded else None,
                "highest_percent": _r(max(graded), 1) if graded else None,
                "lowest_percent": _r(min(graded), 1) if graded else None,
                "graded": len(graded),
                "submitted": sum(1 for c in col_cells if c.status in ("graded", "pending", "late", "returned")),
                "needs_grading": sum(1 for c in col_cells if c.status in ("pending", "late")),
                "missing": sum(1 for c in col_cells if c.status == "missing"),
            },
        })
    totals = [r["total"]["percent"] for r in rows if r["total"]["percent"] is not None]
    return {
        "offering": offering_summary(offering),
        "columns": columns,
        "rows": rows,
        "stats": {
            "students": len(rows),
            "average_percent": _r(sum(totals) / len(totals), 1) if totals else None,
            "missing_total": sum(r["missing"] for r in rows),
            "needs_grading": sum(c["stats"]["needs_grading"] for c in columns),
        },
    }


def offering_summary(offering):
    return {
        "id": offering.pk,
        "course_id": offering.course_id,
        "course_code": offering.course.code,
        "course_title": offering.course.title,
        "section_code": offering.section_code,
        "term": offering.academic_term.name,
        "status": offering.status,
    }


# ─── student result board ──────────────────────────────────────────────────

def student_board(user):
    now = timezone.now()
    enrollments = list(
        CourseEnrollment.objects.filter(student=user, status__in=COUNTED_ENROLLMENT_STATUSES + ("pending",))
        .select_related("course_offering__course", "course_offering__academic_term")
        .order_by("-created_at")
    )
    offering_ids = [e.course_offering_id for e in enrollments]
    items_by = load_items(offering_ids, now)
    students_by = offering_students(offering_ids)
    everyone = {u.pk for users in students_by.values() for u in users} | {user.pk}
    cells = load_cells(items_by, everyone, staff_view=False, now=now)

    from academics.models import CourseResult
    published = {
        r.enrollment_id: r for r in CourseResult.objects.filter(
            enrollment__in=enrollments, published_at__isnull=False
        )
    }

    courses = []
    gp_acc = gp_w = 0.0
    pct_acc = []
    graded_n = pending_n = missing_n = 0
    for e in enrollments:
        off = e.course_offering
        items = items_by[off.pk]
        my_total = course_total(items, lambda i: cells[(user.pk, i.key)])
        peer_totals = []
        for peer in students_by[off.pk]:
            t = my_total if peer.pk == user.pk else course_total(items, lambda i, p=peer.pk: cells[(p, i.key)])
            peer_totals.append((peer.pk, t["percent"]))
        ranks = competition_rank(peer_totals)
        vals = [p for _, p in peer_totals if p is not None]

        item_rows = []
        for i in items:
            c = cells[(user.pk, i.key)]
            peers = [cells[(p.pk, i.key)] for p in students_by[off.pk]]
            peer_pcts = [pc.percent for pc in peers if pc.status == "graded" and pc.percent is not None]
            item_rows.append({
                **i.as_dict(), **c.as_dict(),
                "class_average_percent": _r(sum(peer_pcts) / len(peer_pcts), 1) if peer_pcts else None,
            })

        res = published.get(e.pk)
        courses.append({
            "enrollment_id": e.pk,
            "enrollment_status": e.status,
            "offering": offering_summary(off),
            "credit_hours": _r(off.course.credit_hours),
            "items": item_rows,
            "total": my_total,
            "class_average_percent": _r(sum(vals) / len(vals), 1) if vals else None,
            "rank": ranks.get(user.pk),
            "class_size": len(students_by[off.pk]),
            "published_result": {
                "total_marks": _r(res.total_marks), "grade": res.grade,
                "grade_point": _r(res.grade_point), "result_status": res.result_status,
                "published_at": res.published_at.isoformat(), "remarks": res.remarks or "",
            } if res else None,
        })
        counts = my_total["counts"]
        graded_n += counts["graded"]
        pending_n += counts["pending"] + counts["late"] + counts["returned"]
        missing_n += counts["missing"]
        if my_total["percent"] is not None:
            w = float(off.course.credit_hours or 1)
            gp_acc += my_total["grade_point"] * w
            gp_w += w
            pct_acc.append(my_total["percent"])

    # On-time rate across all of the student's assignment submissions.
    subs = AssignmentSubmission.objects.filter(student=user, assignment__course_offering_id__in=offering_ids)
    sub_list = list(subs.select_related("assignment"))
    on_time = sum(1 for s in sub_list if s.submitted_at <= s.assignment.due_at)

    overall_pct = _r(sum(pct_acc) / len(pct_acc), 1) if pct_acc else None
    letter, _ = letter_for(overall_pct)
    return {
        "generated_at": now.isoformat(),
        "summary": {
            "overall_percent": overall_pct,
            "letter": letter,
            "gpa": _r(gp_acc / gp_w, 2) if gp_w else None,
            "items_graded": graded_n,
            "items_pending": pending_n,
            "items_missing": missing_n,
            "on_time_rate": _r(on_time / len(sub_list) * 100, 1) if sub_list else None,
            "submissions": len(sub_list),
            "courses": len(courses),
        },
        "grade_scale": [{"min_percent": f, "letter": l, "grade_point": g} for f, l, g in GRADE_SCALE],
        "pass_percent": PASS_PERCENT,
        "courses": courses,
    }


# ─── leaderboard ───────────────────────────────────────────────────────────

def period_start(period, institution_id, now=None):
    from academics.models import AcademicTerm

    now = now or timezone.now()
    if period == "month":
        local = timezone.localtime(now)
        return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if period == "term":
        term = AcademicTerm.objects.filter(institution_id=institution_id, is_current=True).first()
        if term is None:
            term = AcademicTerm.objects.filter(
                institution_id=institution_id, start_date__lte=timezone.localdate()
            ).order_by("-start_date").first()
        if term is not None:
            return timezone.make_aware(datetime.datetime.combine(term.start_date, datetime.time.min))
        return now - datetime.timedelta(days=120)
    return None


def leaderboard_scores(offering_ids, since=None):
    """[{user, points, on_time_bonus, attendance_bonus, score, ...}] for every
    counted student of the offerings. Only student-visible marks count."""
    now = timezone.now()
    items_by = load_items(offering_ids, now)
    students_by = offering_students(offering_ids)
    users = {}
    membership = {}
    for oid, us in students_by.items():
        for u in us:
            users[u.pk] = u
            membership.setdefault(u.pk, set()).add(oid)
    cells = load_cells(items_by, users.keys(), staff_view=False, now=now)

    def in_period(dt):
        if since is None:
            return True
        if dt is None:
            return False
        return dt >= since

    rows = {}
    for uid, u in users.items():
        points = 0.0
        graded = 0
        for oid in membership[uid]:
            for item in items_by[oid]:
                c = cells[(uid, item.key)]
                if c.status == "graded" and c.percent is not None and in_period(c.dated):
                    points += c.percent * POINTS_PER_PERCENT
                    graded += 1
        rows[uid] = {"user": u, "points": points, "graded_items": graded,
                     "on_time": 0, "attendance_rate": None}

    sub_q = AssignmentSubmission.objects.filter(
        assignment__course_offering_id__in=offering_ids, student_id__in=users.keys()
    ).values_list("student_id", "submitted_at", "assignment__due_at", "assignment__course_offering_id")
    for sid, submitted_at, due_at, oid in sub_q:
        if oid in membership.get(sid, ()) and submitted_at <= due_at and in_period(submitted_at):
            rows[sid]["on_time"] += 1

    att_q = Attendance.objects.filter(
        class_session__course_offering_id__in=offering_ids, student_id__in=users.keys()
    )
    if since is not None:
        att_q = att_q.filter(class_session__session_date__gte=timezone.localtime(since).date())
    att = {}
    for sid, status in att_q.values_list("student_id", "status"):
        a = att.setdefault(sid, [0.0, 0])
        a[1] += 1
        a[0] += {"present": 1.0, "late": 0.5, "excused": 1.0}.get(status, 0.0)
    for sid, (got, total) in att.items():
        if sid in rows and total:
            rows[sid]["attendance_rate"] = got / total

    out = []
    for r in rows.values():
        on_time_bonus = r["on_time"] * ON_TIME_BONUS
        att_bonus = (r["attendance_rate"] or 0) * ATTENDANCE_BONUS_MAX
        score = round(r["points"] + on_time_bonus + att_bonus, 1)
        out.append({
            **r,
            "score": score,
            "breakdown": {
                "graded_points": round(r["points"], 1),
                "graded_items": r["graded_items"],
                "on_time_submissions": r["on_time"],
                "on_time_bonus": round(on_time_bonus, 1),
                "attendance_rate": _r(r["attendance_rate"] * 100 if r["attendance_rate"] is not None else None, 1),
                "attendance_bonus": round(att_bonus, 1),
            },
        })
    return out


def scoped_offerings(scope, *, offering=None, course=None, institution_id=None):
    if scope == "offering":
        return [offering.pk]
    # Offerings are often run without ever being moved out of "draft", and the
    # offering-scope board already counts them; only skip drafts that haven't
    # started yet (and cancelled ones) so the wider boards stay consistent.
    qs = CourseOffering.objects.exclude(status="cancelled").exclude(
        status="draft", start_date__gt=timezone.localdate()
    )
    if scope == "course":
        qs = qs.filter(course=course)
    else:
        qs = qs.filter(institution_id=institution_id)
    return list(qs.values_list("pk", flat=True))


def student_offering_ids(user):
    return set(
        CourseEnrollment.objects.filter(
            student=user, status__in=COUNTED_ENROLLMENT_STATUSES + ("pending",)
        ).values_list("course_offering_id", flat=True)
    )


