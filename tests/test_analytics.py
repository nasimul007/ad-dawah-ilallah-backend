import datetime
from decimal import Decimal

import pytest
from django.utils import timezone

from academics.models import (
    AcademicTerm, Assignment, AssignmentSubmission, Attendance, ClassSession, Course,
    CourseEnrollment, CourseInstructor, CourseOffering,
)
from analytics.audit import log_action
from analytics.models import AuditLog
from exams.models import Exam, ExamAttempt
from tests.conftest import make_user, results, role

BASE = "/api/analytics"


@pytest.fixture
def other_offering(inst_a):
    """A second offering in institution A that instructor_a does NOT teach."""
    term = AcademicTerm.objects.create(
        institution=inst_a, name="2026 Autumn",
        start_date=datetime.date(2026, 7, 1), end_date=datetime.date(2026, 12, 31),
    )
    course = Course.objects.create(institution=inst_a, code="FQH201", title="Fiqh 201")
    return CourseOffering.objects.create(
        institution=inst_a, course=course, academic_term=term, mode="offline", status="running",
    )


@pytest.fixture
def offering_b(inst_b):
    term = AcademicTerm.objects.create(
        institution=inst_b, name="B term",
        start_date=datetime.date(2026, 1, 1), end_date=datetime.date(2026, 12, 31),
    )
    course = Course.objects.create(institution=inst_b, code="B101", title="B course")
    return CourseOffering.objects.create(
        institution=inst_b, course=course, academic_term=term, mode="online", status="running",
    )


def _past_assignment(offering, title="Past", days=3, max_marks="10"):
    return Assignment.objects.create(
        course_offering=offering, title=title, type="homework", max_marks=Decimal(max_marks),
        due_at=timezone.now() - datetime.timedelta(days=days),
    )


# ─── teaching overview ──────────────────────────────────────────────────────

def test_teaching_overview_lists_only_taught_offerings(api, instructor_a, academic_setup, other_offering):
    res = api(instructor_a).get(f"{BASE}/teaching/overview/")
    assert res.status_code == 200
    ids = [r["id"] for r in res.json()["results"]]
    assert ids == [academic_setup["offering"].id]
    row = res.json()["results"][0]
    assert row["student_count"] == 2
    assert row["upcoming_deadlines"][0]["id"] == academic_setup["assignment"].id


def test_teaching_overview_primary_educator_counts(api, inst_a, other_offering):
    teacher = make_user("teacher_p", "instructor", inst_a)
    other_offering.primary_educator = teacher
    other_offering.save()
    res = api(teacher).get(f"{BASE}/teaching/overview/")
    assert [r["id"] for r in res.json()["results"]] == [other_offering.id]


def test_teaching_overview_all_for_managers_only(api, admin_a, instructor_a, academic_setup, other_offering, offering_b):
    res = api(admin_a).get(f"{BASE}/teaching/overview/?all=1")
    ids = {r["id"] for r in res.json()["results"]}
    assert ids == {academic_setup["offering"].id, other_offering.id}  # never institution B
    # A teacher without COURSES_MANAGE can't widen the scope.
    limited = _limited_teacher(instructor_a.institution, academic_setup["offering"])
    res = api(limited).get(f"{BASE}/teaching/overview/?all=1")
    assert {r["id"] for r in res.json()["results"]} == {academic_setup["offering"].id}


def _limited_teacher(inst, offering=None, username="teacher_limited"):
    from accounts.models import Permission, Role

    r, _ = Role.objects.get_or_create(name="Viewer teacher")
    r.permissions.add(*Permission.objects.filter(code__in=["COURSES_VIEW", "ASSIGNMENTS_GRADE"]))
    user = make_user(username, None, inst)
    user.roles.add(r)
    if offering is not None:
        CourseInstructor.objects.create(course_offering=offering, user=user)
    return user


def test_teaching_overview_forbidden_for_students(api, student_a, academic_setup):
    assert api(student_a).get(f"{BASE}/teaching/overview/").status_code == 403


# ─── roster ─────────────────────────────────────────────────────────────────

def test_roster_metrics_and_at_risk(api, instructor_a, student_a, other_student, academic_setup):
    off = academic_setup["offering"]
    a1 = _past_assignment(off, "A1")
    _past_assignment(off, "A2")
    AssignmentSubmission.objects.create(assignment=a1, student=other_student, marks_obtained=Decimal("9"))
    today = timezone.localdate()
    for i in range(4):
        s = ClassSession.objects.create(course_offering=off, session_date=today - datetime.timedelta(days=i + 1))
        Attendance.objects.create(class_session=s, student=student_a, status="present" if i == 0 else "absent")
        Attendance.objects.create(class_session=s, student=other_student, status="present")

    res = api(instructor_a).get(f"{BASE}/teaching/offerings/{off.id}/roster/")
    assert res.status_code == 200
    rows = {r["student"]["id"]: r for r in res.json()["results"]}
    risky = rows[student_a.id]
    assert risky["attendance_rate"] == 25.0
    assert risky["assignments_missing"] == 2
    assert risky["at_risk"] is True
    assert set(risky["risk_reasons"]) == {"low_attendance", "missing_work"}
    ok = rows[other_student.id]
    assert ok["attendance_rate"] == 100.0
    assert ok["assignments_missing"] == 1
    assert ok["avg_score"] == 90.0
    assert ok["at_risk"] is False
    assert res.json()["summary"]["at_risk_count"] == 1


def test_roster_forbidden_for_non_teaching_instructor(api, inst_a, academic_setup):
    # Without COURSES_MANAGE, only offerings you teach are visible.
    stranger = _limited_teacher(inst_a, username="teacher_z")
    res = api(stranger).get(f"{BASE}/teaching/offerings/{academic_setup['offering'].id}/roster/")
    assert res.status_code == 403


def test_roster_cross_institution_admin_forbidden(api, admin_b, academic_setup):
    res = api(admin_b).get(f"{BASE}/teaching/offerings/{academic_setup['offering'].id}/roster/")
    assert res.status_code == 403


# ─── grading queue ──────────────────────────────────────────────────────────

@pytest.fixture
def queue_setup(academic_setup, student_a, other_student, other_offering, inst_a):
    off = academic_setup["offering"]
    a = academic_setup["assignment"]
    ungraded = AssignmentSubmission.objects.create(assignment=a, student=student_a)
    AssignmentSubmission.objects.create(assignment=a, student=other_student, marks_obtained=Decimal("5"))
    old = AssignmentSubmission.objects.create(assignment=_past_assignment(off, "Old", days=20), student=other_student)
    AssignmentSubmission.objects.filter(pk=old.pk).update(
        submitted_at=timezone.now() - datetime.timedelta(days=15)
    )
    exam = Exam.objects.create(institution=inst_a, course_offering=off, title="Midterm", status="published")
    review = ExamAttempt.objects.create(
        exam=exam, student=student_a, status="submitted", needs_review=True,
        submitted_at=timezone.now() - datetime.timedelta(hours=2),
    )
    ExamAttempt.objects.create(exam=exam, student=other_student, status="in_progress", needs_review=True)
    # Ungraded work in an offering instructor_a does not teach.
    foreign = make_user("student_f", "student", inst_a)
    AssignmentSubmission.objects.create(assignment=_past_assignment(other_offering, "Foreign"), student=foreign)
    return {"ungraded": ungraded, "old": old, "exam": exam, "review": review, "assignment": a}


def test_grading_queue_contents_for_instructor(api, instructor_a, queue_setup):
    res = api(instructor_a).get(f"{BASE}/grading-queue/")
    assert res.status_code == 200
    body = res.json()
    keys = [i["key"] for i in body["results"]]
    # Oldest first; in-progress attempts and graded work excluded; other offering excluded.
    assert keys[0] == f"assignment-{queue_setup['old'].id}"
    assert set(keys) == {
        f"assignment-{queue_setup['old'].id}",
        f"assignment-{queue_setup['ungraded'].id}",
        f"exam-{queue_setup['review'].id}",
    }
    assert body["counts"] == {"total": 3, "assignment": 2, "exam": 1, "overdue": 1}
    by_key = {i["key"]: i for i in body["results"]}
    sub = queue_setup["ungraded"]
    assert by_key[f"assignment-{sub.id}"]["url"] == (
        f"/gradebook/assignments/{queue_setup['assignment'].id}?submission={sub.id}"
    )
    att = queue_setup["review"]
    assert by_key[f"exam-{att.id}"]["url"] == f"/exam-builder/{queue_setup['exam'].id}/responses/{att.id}"
    assert by_key[f"assignment-{queue_setup['old'].id}"]["overdue"] is True


def test_grading_queue_filters(api, instructor_a, queue_setup):
    client = api(instructor_a)
    assert [i["type"] for i in client.get(f"{BASE}/grading-queue/?type=exam").json()["results"]] == ["exam"]
    overdue = client.get(f"{BASE}/grading-queue/?overdue=1").json()["results"]
    assert [i["key"] for i in overdue] == [f"assignment-{queue_setup['old'].id}"]


def test_grading_queue_manager_sees_institution(api, admin_a, admin_b, instructor_a, queue_setup):
    body = api(admin_a).get(f"{BASE}/grading-queue/").json()
    assert body["scope"] == "institution"
    assert body["counts"]["total"] == 4  # includes the offering nobody "teaches"
    # Instructors (who hold COURSES_MANAGE) can opt in to the wider view.
    assert api(instructor_a).get(f"{BASE}/grading-queue/?all=1").json()["counts"]["total"] == 4
    assert api(admin_b).get(f"{BASE}/grading-queue/").json()["counts"]["total"] == 0


def test_grading_queue_forbidden_for_students(api, student_a):
    assert api(student_a).get(f"{BASE}/grading-queue/").status_code == 403


# ─── overview dashboard ─────────────────────────────────────────────────────

def test_overview_requires_analytics_view(api, instructor_a, student_a):
    assert api(instructor_a).get(f"{BASE}/overview/").status_code == 403
    assert api(student_a).get(f"{BASE}/overview/").status_code == 403


def test_overview_is_institution_scoped(api, admin_a, admin_b, academic_setup, offering_b, inst_b):
    academic_setup["offering"].status = "running"
    academic_setup["offering"].save()
    b_student = make_user("student_b", "student", inst_b)
    CourseEnrollment.objects.create(course_offering=offering_b, student=b_student, status="active")

    res = api(admin_a).get(f"{BASE}/overview/?days=30")
    assert res.status_code == 200
    body = res.json()
    assert body["kpis"]["active_enrollments"] == 2
    assert body["kpis"]["students"] == 2
    assert body["kpis"]["new_enrollments"]["current"] == 2
    assert [o["id"] for o in body["offering_health"]] == [academic_setup["offering"].id]
    assert len(body["series"]["enrollments_per_week"]) >= 4

    body_b = api(admin_b).get(f"{BASE}/overview/").json()
    assert body_b["kpis"]["active_enrollments"] == 1


def test_overview_at_risk(api, admin_a, student_a, academic_setup):
    off = academic_setup["offering"]
    off.status = "running"
    off.save()
    _past_assignment(off, "X1")
    _past_assignment(off, "X2")
    body = api(admin_a).get(f"{BASE}/overview/").json()
    ids = {r["student"]["id"] for r in body["at_risk"]}
    assert student_a.id in ids


def test_overview_super_admin_institution_filter(api, super_admin, academic_setup, offering_b, inst_b):
    CourseEnrollment.objects.create(
        course_offering=offering_b, student=make_user("sb", "student", inst_b), status="active"
    )
    assert api(super_admin).get(f"{BASE}/overview/").json()["kpis"]["active_enrollments"] == 3
    res = api(super_admin).get(f"{BASE}/overview/?institution={inst_b.id}")
    assert res.json()["kpis"]["active_enrollments"] == 1


# ─── audit log ──────────────────────────────────────────────────────────────

def _auditor(inst):
    user = make_user(f"auditor_{inst.code}", "institution_admin", inst)
    from accounts.models import Permission, Role

    r = Role.objects.create(name=f"Auditor {inst.code}")
    r.permissions.add(Permission.objects.get(code="SYSTEM_VIEW_AUDIT_LOGS"))
    user.roles.add(r)
    return user


def test_audit_logs_scoping(api, admin_a, super_admin, inst_a, inst_b):
    log_action(admin_a, "exam.publish", summary="A thing", institution=inst_a)
    log_action(None, "payment.verify", summary="B thing", institution=inst_b)

    # Institution admins don't hold SYSTEM_VIEW_AUDIT_LOGS by default.
    assert api(admin_a).get(f"{BASE}/audit-logs/").status_code == 403

    auditor = _auditor(inst_a)
    rows = results(api(auditor).get(f"{BASE}/audit-logs/?action=exam"))
    assert [r["summary"] for r in rows] == ["A thing"]
    rows = results(api(auditor).get(f"{BASE}/audit-logs/"))
    assert all(r["institution"] is None or r["institution"]["id"] == inst_a.id for r in rows)
    assert "B thing" not in {r["summary"] for r in rows}

    everything = results(api(super_admin).get(f"{BASE}/audit-logs/?page_size=200"))
    assert {"A thing", "B thing"} <= {r["summary"] for r in everything}


def test_audit_log_csv_export(api, super_admin, inst_a):
    log_action(super_admin, "exam.publish", summary="=HYPERLINK(evil)", institution=inst_a)
    res = api(super_admin).get(f"{BASE}/audit-logs/export/?action=exam")
    assert res.status_code == 200
    assert res["Content-Type"].startswith("text/csv")
    text = res.content.decode("utf-8-sig")
    assert "exam.publish" in text
    assert "'=HYPERLINK(evil)" in text


def test_role_change_is_audited(inst_a):
    user = make_user("someone", None, inst_a)
    user.roles.add(role("instructor"))
    log = AuditLog.objects.filter(action="user.role_change", target_id=str(user.pk)).latest("created_at")
    assert log.changes == {"added": ["instructor"]}
    assert log.institution_id == inst_a.id


def test_deactivation_is_audited(inst_a):
    user = make_user("leaver", "student", inst_a)
    user.is_active = False
    user.save()
    assert AuditLog.objects.filter(action="user.deactivate", target_id=str(user.pk)).exists()
