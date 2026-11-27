"""RBAC resolution, seeding and user/role privilege-escalation guards."""
from unittest import mock

import pytest
from django.core.management import call_command

from accounts.models import Permission, Role, User
from tests.conftest import make_user, results, role

pytestmark = pytest.mark.django_db


# ── role / permission resolution ────────────────────────────────────────────

def test_super_admin_role_matches_on_code_not_name(inst_a):
    r = role("super_admin")
    r.name = "SUPER ADMIN"  # the legacy seeded display name
    r.save()
    user = make_user("boss", "super_admin", inst_a)
    assert user.is_super_admin
    assert user.has_permission_code("ANY_CODE_AT_ALL")


def test_student_role_code_resolves(student_a):
    assert student_a.has_role_code("student")
    assert student_a.has_permission_code("LEARNER_ACCESS")
    assert not student_a.has_permission_code("COURSES_VIEW")


def test_renaming_role_keeps_code():
    r = role("student")
    r.name = "Learner"
    r.save()
    r.refresh_from_db()
    assert r.code == "student"


def test_permission_codes_cached_per_instance(student_a, django_assert_num_queries):
    student_a.has_permission_code("LEARNER_ACCESS")  # warm (2 queries max)
    with django_assert_num_queries(0):
        for _ in range(5):
            student_a.has_permission_code("COURSES_VIEW")
            student_a.has_role_code("student")


def test_inactive_user_has_no_permissions(inst_a):
    user = make_user("gone", "institution_admin", inst_a, is_active=False)
    assert not user.has_permission_code("COURSES_VIEW")


def test_seed_rbac_is_idempotent():
    before = (Permission.objects.count(), Role.objects.count())
    call_command("seed_rbac", verbosity=0)
    call_command("seed_rbac", verbosity=0)
    assert (Permission.objects.count(), Role.objects.count()) == before
    assert set(Role.objects.values_list("code", flat=True)) >= {
        "super_admin", "institution_admin", "instructor", "student",
    }


# ── /users/me ──────────────────────────────────────────────────────────────

def test_me_returns_role_and_permission_codes(api, student_a):
    data = api(student_a).get("/api/accounts/users/me/").json()
    assert data["role_codes"] == ["student"]
    assert data["permission_codes"] == ["LEARNER_ACCESS"]
    assert data["is_super_admin"] is False


def test_me_super_admin_gets_all_codes(api, super_admin):
    data = api(super_admin).get("/api/accounts/users/me/").json()
    assert data["is_super_admin"] is True
    assert "USER_MANAGEMENT" in data["permission_codes"]


# ── public signup ───────────────────────────────────────────────────────────

@mock.patch("accounts.views.verify_turnstile", return_value=True)
def test_signup_ignores_institution_roles_and_photo(_ts, api, inst_a):
    resp = api().post("/api/accounts/users/", {
        "username": "newbie", "full_name": "New Bie", "password": "Very-strong-pass-42",
        "institution": inst_a.pk, "roles": [role("super_admin").pk],
        "profile_photo": "https://evil.example/x.png", "is_active": True,
    }, format="json")
    assert resp.status_code == 201, resp.content
    user = User.objects.get(username="newbie")
    assert user.institution_id is None
    assert user.profile_photo is None
    assert set(user.roles.values_list("code", flat=True)) == {"student"}


# ── role escalation ─────────────────────────────────────────────────────────

def test_admin_cannot_grant_super_admin(api, admin_a, student_a):
    resp = api(admin_a).patch(
        f"/api/accounts/users/{student_a.pk}/", {"roles": [role("super_admin").pk]}, format="json"
    )
    assert resp.status_code == 400
    assert not student_a.roles.filter(code="super_admin").exists()


def test_admin_cannot_change_own_roles(api, admin_a):
    resp = api(admin_a).patch(
        f"/api/accounts/users/{admin_a.pk}/", {"roles": [role("super_admin").pk]}, format="json"
    )
    assert resp.status_code == 400


def test_admin_cannot_grant_role_with_permissions_they_lack(api, admin_a, student_a):
    powerful = Role.objects.create(name="Auditor")
    powerful.permissions.add(Permission.objects.get(code="SYSTEM_VIEW_AUDIT_LOGS"))
    resp = api(admin_a).patch(
        f"/api/accounts/users/{student_a.pk}/", {"roles": [powerful.pk]}, format="json"
    )
    assert resp.status_code == 400


def test_admin_can_grant_instructor_role(api, admin_a, student_a):
    resp = api(admin_a).patch(
        f"/api/accounts/users/{student_a.pk}/", {"roles": [role("instructor").pk]}, format="json"
    )
    assert resp.status_code == 200, resp.content


def test_admin_cannot_create_role_with_unheld_permissions(api, admin_a):
    perm = Permission.objects.get(code="INSTITUTION_MANAGE")
    resp = api(admin_a).post("/api/accounts/roles/", {"name": "Sneaky", "permissions": [perm.pk]}, format="json")
    assert resp.status_code == 400


def test_super_admin_can_grant_super_admin(api, super_admin, student_a):
    resp = api(super_admin).patch(
        f"/api/accounts/users/{student_a.pk}/", {"roles": [role("super_admin").pk]}, format="json"
    )
    assert resp.status_code == 200


# ── institution scoping of user management ─────────────────────────────────

def test_admin_only_lists_own_institution_users(api, admin_a, admin_b, student_a):
    usernames = {u["username"] for u in results(api(admin_a).get("/api/accounts/users/"))}
    assert "student_a" in usernames
    assert "admin_b" not in usernames


def test_admin_cannot_edit_other_institution_user(api, admin_a, admin_b):
    resp = api(admin_a).patch(f"/api/accounts/users/{admin_b.pk}/", {"full_name": "Hacked"}, format="json")
    assert resp.status_code == 404


def test_admin_cannot_move_user_to_other_institution(api, admin_a, student_a, inst_b):
    resp = api(admin_a).patch(f"/api/accounts/users/{student_a.pk}/", {"institution": inst_b.pk}, format="json")
    assert resp.status_code == 400


def test_admin_cannot_modify_super_admin(api, admin_a, super_admin):
    resp = api(admin_a).patch(f"/api/accounts/users/{super_admin.pk}/", {"full_name": "x"}, format="json")
    assert resp.status_code == 403


# ── password change revokes sessions ───────────────────────────────────────

def test_change_password_blacklists_existing_refresh_tokens(api, student_a):
    from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
    from rest_framework_simplejwt.tokens import RefreshToken

    old = RefreshToken.for_user(student_a)
    resp = api(student_a).post("/api/accounts/users/change-password/", {
        "old_password": "Pass-w0rd-123", "new_password": "Brand-new-pass-77",
    }, format="json")
    assert resp.status_code == 200, resp.content
    assert BlacklistedToken.objects.filter(token__jti=old["jti"]).exists()
    assert "access_token" in resp.cookies


# ── client IP ───────────────────────────────────────────────────────────────

def test_client_ip_ignores_spoofed_forwarded_for(rf, settings):
    from accounts.auth_views import _client_ip

    settings.TRUSTED_PROXY_COUNT = 1
    req = rf.get("/", HTTP_X_FORWARDED_FOR="6.6.6.6, 203.0.113.9", REMOTE_ADDR="10.0.0.2")
    assert _client_ip(req) == "203.0.113.9"

    settings.TRUSTED_PROXY_COUNT = 0
    assert _client_ip(req) == "10.0.0.2"


@mock.patch("accounts.views.verify_turnstile", return_value=True)
def test_signup_lands_in_default_institution(_ts, api, inst_a, settings):
    settings.DEFAULT_SIGNUP_INSTITUTION_CODE = inst_a.code
    resp = api().post("/api/accounts/users/", {
        "username": "joiner", "full_name": "Joiner", "password": "Very-strong-pass-42",
    }, format="json")
    assert resp.status_code == 201, resp.content
    assert User.objects.get(username="joiner").institution_id == inst_a.pk


@mock.patch("accounts.views.verify_turnstile", return_value=True)
def test_admin_created_user_defaults_to_admin_institution(_ts, api, admin_a):
    resp = api(admin_a).post("/api/accounts/users/", {
        "username": "made_by_admin", "full_name": "M", "password": "Very-strong-pass-42",
    }, format="json")
    assert resp.status_code == 201, resp.content
    assert User.objects.get(username="made_by_admin").institution_id == admin_a.institution_id


def test_student_can_edit_own_profile_but_not_privileged_fields(api, student_a, inst_b):
    resp = api(student_a).patch("/api/accounts/users/me/", {
        "full_name": "Renamed", "phone": "0170", "institution": inst_b.pk,
        "roles": [role("super_admin").pk], "is_active": False,
    }, format="json")
    assert resp.status_code == 200, resp.content
    student_a.refresh_from_db()
    assert student_a.full_name == "Renamed" and student_a.phone == "0170"
    assert student_a.institution_id != inst_b.pk
    assert student_a.is_active
    assert not student_a.roles.filter(code="super_admin").exists()


def test_institution_admin_can_create_student_account(admin_a, inst_a):
    from rest_framework.test import APIClient
    c = APIClient(); c.force_authenticate(admin_a)
    res = c.post("/api/accounts/users/", {
        "username": "new_learner", "full_name": "New Learner", "password": "Str0ng-Pass-123!",
        "roles": [role("student").pk], "institution": inst_a.pk,
    }, format="json")
    assert res.status_code in (200, 201), res.data


def test_institution_admin_still_cannot_assign_instructor_beyond_permissions(admin_a):
    # Instructors' permissions are a subset of the admin's, so this stays allowed;
    # super_admin must remain blocked.
    from rest_framework.test import APIClient
    c = APIClient(); c.force_authenticate(admin_a)
    res = c.post("/api/accounts/users/", {
        "username": "x_sa", "full_name": "X", "password": "Str0ng-Pass-123!",
        "roles": [role("super_admin").pk],
    }, format="json")
    assert res.status_code == 400


def test_institution_admin_can_edit_offering_they_do_not_teach(admin_a, inst_a):
    import datetime
    from rest_framework.test import APIClient
    from academics.models import AcademicTerm, Course, CourseOffering
    term = AcademicTerm.objects.create(institution=inst_a, name="T", start_date=datetime.date(2026, 1, 1), end_date=datetime.date(2026, 12, 31))
    course = Course.objects.create(institution=inst_a, code="C1", title="C1")
    off = CourseOffering.objects.create(institution=inst_a, course=course, academic_term=term, status="draft")
    c = APIClient(); c.force_authenticate(admin_a)
    res = c.patch(f"/api/academics/course-offerings/{off.pk}/", {"section_code": "B"}, format="json")
    assert res.status_code == 200, res.data


def test_instructor_cannot_edit_offering_they_do_not_teach(inst_a):
    import datetime
    from rest_framework.test import APIClient
    from academics.models import AcademicTerm, Course, CourseOffering
    teacher = make_user("lone_teacher", "instructor", inst_a)
    term = AcademicTerm.objects.create(institution=inst_a, name="T", start_date=datetime.date(2026, 1, 1), end_date=datetime.date(2026, 12, 31))
    course = Course.objects.create(institution=inst_a, code="C2", title="C2")
    off = CourseOffering.objects.create(institution=inst_a, course=course, academic_term=term, status="draft")
    c = APIClient(); c.force_authenticate(teacher)
    res = c.patch(f"/api/academics/course-offerings/{off.pk}/", {"section_code": "B"}, format="json")
    assert res.status_code == 403
