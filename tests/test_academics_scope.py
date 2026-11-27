"""Learner scoping, cross-institution integrity and grading rules in academics."""
import datetime
from decimal import Decimal

import pytest
from django.utils import timezone

from academics.models import (
    AcademicTerm, AssessmentResult, Course, CourseEnrollment, CourseOffering, CourseResult,
)
from tests.conftest import make_user, results

pytestmark = pytest.mark.django_db


# ── learner scope ───────────────────────────────────────────────────────────

def test_student_sees_only_own_enrollments(api, student_a, academic_setup):
    rows = results(api(student_a).get("/api/academics/course-enrollments/"))
    assert [r["id"] for r in rows] == [academic_setup["enrollment"].pk]


def test_student_sees_assignments_of_enrolled_offerings(api, student_a, academic_setup):
    rows = results(api(student_a).get("/api/academics/assignments/"))
    assert [r["id"] for r in rows] == [academic_setup["assignment"].pk]


def test_unenrolled_student_sees_nothing(api, inst_a, academic_setup):
    outsider = make_user("outsider", "student", inst_a)
    assert results(api(outsider).get("/api/academics/assignments/")) == []
    assert results(api(outsider).get("/api/academics/course-enrollments/")) == []


def test_student_cannot_reach_staff_endpoints(api, student_a, academic_setup):
    assert api(student_a).get("/api/academics/courses/").status_code == 403
    assert api(student_a).get("/api/academics/course-offerings/").status_code == 403


def test_student_cannot_create_enrollment(api, student_a, academic_setup):
    resp = api(student_a).post("/api/academics/course-enrollments/", {
        "course_offering": academic_setup["offering"].pk, "student": student_a.pk,
    }, format="json")
    assert resp.status_code == 403


def test_student_only_sees_published_course_results(api, student_a, academic_setup):
    CourseResult.objects.create(
        enrollment=academic_setup["enrollment"], total_marks=Decimal("80"),
        grade="A", result_status="pass",
    )
    assert results(api(student_a).get("/api/academics/course-results/")) == []

    CourseResult.objects.update(published_at=timezone.now())
    assert len(results(api(student_a).get("/api/academics/course-results/"))) == 1


def test_student_can_submit_assignment(api, student_a, academic_setup):
    resp = api(student_a).post("/api/academics/assignment-submissions/", {
        "assignment": academic_setup["assignment"].pk, "text_answer": "My essay",
    }, format="json")
    assert resp.status_code == 201, resp.content
    assert resp.json()["student"] == student_a.pk


# ── cross-institution integrity ─────────────────────────────────────────────

def test_admin_course_create_ignores_foreign_institution(api, admin_a, inst_b):
    resp = api(admin_a).post("/api/academics/courses/", {
        "institution": inst_b.pk, "code": "fiq201", "title": "Fiqh",
    }, format="json")
    assert resp.status_code == 201, resp.content
    course = Course.objects.get(code="FIQ201")
    assert course.institution_id == admin_a.institution_id


def test_admin_cannot_enroll_into_other_institution_offering(api, admin_b, academic_setup, inst_b):
    b_student = make_user("b_student", "student", inst_b)
    resp = api(admin_b).post("/api/academics/course-enrollments/", {
        "course_offering": academic_setup["offering"].pk, "student": b_student.pk,
    }, format="json")
    assert resp.status_code == 400


def test_admin_cannot_enroll_other_institution_student(api, admin_a, academic_setup, inst_b):
    b_student = make_user("b_student", "student", inst_b)
    academic_setup["offering"].max_students = None
    academic_setup["offering"].save()
    resp = api(admin_a).post("/api/academics/course-enrollments/", {
        "course_offering": academic_setup["offering"].pk, "student": b_student.pk,
    }, format="json")
    assert resp.status_code == 400


def test_offering_rejects_course_from_other_institution(api, super_admin, admin_b, inst_a, inst_b, academic_setup):
    foreign_term = AcademicTerm.objects.create(
        institution=inst_b, name="B term",
        start_date=datetime.date(2026, 1, 1), end_date=datetime.date(2026, 6, 1),
    )
    resp = api(admin_b).post("/api/academics/course-offerings/", {
        "course": academic_setup["course"].pk, "academic_term": foreign_term.pk, "mode": "online",
    }, format="json")
    assert resp.status_code == 400


def test_capacity_counts_other_enrollments_only(api, admin_a, instructor_a, academic_setup):
    # Offering is full (2/2). Updating an existing enrollment must not be
    # blocked by counting itself.
    enr = academic_setup["enrollment"]
    resp = api(admin_a).patch(
        f"/api/academics/course-enrollments/{enr.pk}/", {"remarks": "note"}, format="json"
    )
    assert resp.status_code == 200, resp.content

    newcomer = make_user("late", "student", academic_setup["offering"].institution)
    resp = api(admin_a).post("/api/academics/course-enrollments/", {
        "course_offering": academic_setup["offering"].pk, "student": newcomer.pk,
    }, format="json")
    assert resp.status_code == 400
    assert not CourseEnrollment.objects.filter(student=newcomer).exists()


# ── grading integrity ───────────────────────────────────────────────────────

def test_graded_by_is_set_server_side(api, instructor_a, admin_a, academic_setup):
    resp = api(instructor_a).post("/api/academics/assessment-results/", {
        "assessment": academic_setup["assessment"].pk,
        "enrollment": academic_setup["enrollment"].pk,
        "marks_obtained": "40", "graded_by": admin_a.pk,
    }, format="json")
    assert resp.status_code == 201, resp.content
    assert AssessmentResult.objects.get().graded_by_id == instructor_a.pk


def test_assessment_marks_cannot_exceed_max(api, instructor_a, academic_setup):
    resp = api(instructor_a).post("/api/academics/assessment-results/", {
        "assessment": academic_setup["assessment"].pk,
        "enrollment": academic_setup["enrollment"].pk,
        "marks_obtained": "51",
    }, format="json")
    assert resp.status_code == 400


def test_assessment_result_enrollment_must_match_offering(api, instructor_a, inst_a, academic_setup):
    term = academic_setup["term"]
    other_course = Course.objects.create(institution=inst_a, code="SIR1", title="Seerah")
    other_offering = CourseOffering.objects.create(
        institution=inst_a, course=other_course, academic_term=term, mode="online",
    )
    stray = CourseEnrollment.objects.create(
        course_offering=other_offering, student=make_user("s3", "student", inst_a)
    )
    resp = api(instructor_a).post("/api/academics/assessment-results/", {
        "assessment": academic_setup["assessment"].pk,
        "enrollment": stray.pk, "marks_obtained": "10",
    }, format="json")
    assert resp.status_code == 400


def test_course_result_requires_offering_instructor(api, inst_a, academic_setup):
    other_teacher = make_user("teacher_b", "instructor", inst_a)
    resp = api(other_teacher).post("/api/academics/course-results/", {
        "enrollment": academic_setup["enrollment"].pk, "total_marks": "90",
        "grade": "A+", "result_status": "pass",
    }, format="json")
    assert resp.status_code == 403


def test_submission_grading_bounds_and_late_penalty(api, instructor_a, student_a, academic_setup):
    assignment = academic_setup["assignment"]
    assignment.allow_late_submission = True
    assignment.late_penalty_percent = Decimal("20")
    assignment.due_at = timezone.now() - datetime.timedelta(days=1)
    assignment.save()

    created = api(student_a).post("/api/academics/assignment-submissions/", {
        "assignment": assignment.pk, "text_answer": "late",
    }, format="json")
    assert created.status_code == 201, created.content
    sid = created.json()["id"]
    assert created.json()["is_late"] is True

    too_high = api(instructor_a).patch(
        f"/api/academics/assignment-submissions/{sid}/", {"marks_obtained": "11"}, format="json"
    )
    assert too_high.status_code == 400

    ok = api(instructor_a).patch(
        f"/api/academics/assignment-submissions/{sid}/", {"marks_obtained": "10"}, format="json"
    )
    assert ok.status_code == 200, ok.content
    assert ok.json()["final_marks"] == "8.00"
    assert ok.json()["graded_by"] == instructor_a.pk


# ── query-string filters ────────────────────────────────────────────────────

def test_filters_are_applied(api, admin_a, inst_a, student_a, academic_setup):
    term = academic_setup["term"]
    other_course = Course.objects.create(institution=inst_a, code="SIR2", title="Seerah 2")
    other_offering = CourseOffering.objects.create(
        institution=inst_a, course=other_course, academic_term=term, mode="online", status="running",
    )
    CourseEnrollment.objects.create(course_offering=other_offering, student=make_user("p1", "student", inst_a), status="pending")
    client = api(admin_a)

    pending = results(client.get("/api/academics/course-enrollments/?status=pending"))
    assert [e["status"] for e in pending] == ["pending"]

    running = results(client.get("/api/academics/course-offerings/?status=running"))
    assert [o["id"] for o in running] == [other_offering.pk]

    by_term = results(client.get(f"/api/academics/course-offerings/?term={term.pk}"))
    assert len(by_term) == 2

    scoped = results(client.get(f"/api/academics/assignments/?course_offering={other_offering.pk}"))
    assert scoped == []
