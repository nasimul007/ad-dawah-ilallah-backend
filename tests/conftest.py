import datetime
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from academics.models import (
    AcademicTerm, Assessment, Assignment, Course, CourseEnrollment,
    CourseInstructor, CourseOffering,
)
from accounts.models import Role, User
from institutions.models import Institution


@pytest.fixture(autouse=True)
def rbac(db):
    call_command("seed_rbac", verbosity=0)


def role(code):
    return Role.objects.get(code=code)


def make_user(username, role_code=None, institution=None, **extra):
    user = User.objects.create(username=username, full_name=username.title(), institution=institution, **extra)
    user.set_password("Pass-w0rd-123")
    user.save()
    if role_code:
        user.roles.add(role(role_code))
    return user


@pytest.fixture
def inst_a(db):
    return Institution.objects.create(name="Institution A", code="INST-A")


@pytest.fixture
def inst_b(db):
    return Institution.objects.create(name="Institution B", code="INST-B")


@pytest.fixture
def super_admin(inst_a):
    return make_user("root", "super_admin", inst_a)


@pytest.fixture
def admin_a(inst_a):
    return make_user("admin_a", "institution_admin", inst_a)


@pytest.fixture
def admin_b(inst_b):
    return make_user("admin_b", "institution_admin", inst_b)


@pytest.fixture
def instructor_a(inst_a):
    return make_user("teacher_a", "instructor", inst_a)


@pytest.fixture
def student_a(inst_a):
    return make_user("student_a", "student", inst_a)


@pytest.fixture
def other_student(inst_a):
    return make_user("student_x", "student", inst_a)


@pytest.fixture
def academic_setup(inst_a, instructor_a, student_a, other_student):
    """One term/course/offering in institution A, taught by instructor_a,
    with student_a and other_student enrolled."""
    term = AcademicTerm.objects.create(
        institution=inst_a, name="2026 Spring",
        start_date=datetime.date(2026, 1, 1), end_date=datetime.date(2026, 6, 30),
    )
    course = Course.objects.create(institution=inst_a, code="AQD101", title="Aqeedah 101")
    offering = CourseOffering.objects.create(
        institution=inst_a, course=course, academic_term=term, mode="online", max_students=2,
    )
    CourseInstructor.objects.create(course_offering=offering, user=instructor_a, role="primary")
    enr = CourseEnrollment.objects.create(course_offering=offering, student=student_a, status="active")
    other = CourseEnrollment.objects.create(course_offering=offering, student=other_student, status="active")
    assignment = Assignment.objects.create(
        course_offering=offering, title="Essay", type="homework", max_marks=Decimal("10"),
        due_at=timezone.now() + datetime.timedelta(days=7),
    )
    assessment = Assessment.objects.create(
        course_offering=offering, title="Mid", type="midterm",
        assessment_date=datetime.date(2026, 3, 1), max_marks=Decimal("50"),
    )
    return {
        "term": term, "course": course, "offering": offering, "enrollment": enr,
        "other_enrollment": other, "assignment": assignment, "assessment": assessment,
    }


@pytest.fixture
def api():
    def _client(user=None):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user)
        return client
    return _client


def results(response):
    data = response.json()
    if isinstance(data, dict):
        for key in ("results", "data"):
            if key in data:
                inner = data[key]
                if isinstance(inner, dict) and "results" in inner:
                    return inner["results"]
                return inner
    return data
