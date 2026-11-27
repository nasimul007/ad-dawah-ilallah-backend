import datetime
from decimal import Decimal

import pytest

from academics.models import AcademicTerm, Course, CourseEnrollment, CourseOffering
from catalog.models import Coupon, CourseListing, EnrollmentRequest, ManualPayment
from tests.conftest import make_user


@pytest.fixture
def setup(inst_a):
    term = AcademicTerm.objects.create(
        institution=inst_a, name="2026 Autumn",
        start_date=datetime.date(2026, 1, 1), end_date=datetime.date(2030, 12, 31),
    )
    course = Course.objects.create(institution=inst_a, code="FIQ101", title="Fiqh 101", category="Fiqh", level="beginner")
    offering = CourseOffering.objects.create(
        institution=inst_a, course=course, academic_term=term, mode="online", max_students=2, status="running",
    )
    paid = CourseListing.objects.create(
        institution=inst_a, course=course, slug="fiqh-101", price=Decimal("1000"), is_published=True,
        requires_approval=True,
    )
    free_course = Course.objects.create(institution=inst_a, code="AQD100", title="Aqeedah Intro")
    free_offering = CourseOffering.objects.create(
        institution=inst_a, course=free_course, academic_term=term, mode="online", max_students=1, status="running",
    )
    free = CourseListing.objects.create(
        institution=inst_a, course=free_course, slug="aqeedah-intro", is_free=True, is_published=True,
        requires_approval=False,
    )
    return {"offering": offering, "paid": paid, "free_offering": free_offering, "free": free}


def apply(client, listing, offering, **extra):
    return client.post("/api/catalog/requests/", {"listing": listing.slug, "course_offering": offering.pk, **extra}, format="json")


def test_public_catalog_is_anonymous(api, setup):
    r = api().get("/api/catalog/listings/")
    assert r.status_code == 200
    slugs = {row["slug"] for row in r.json()["results"]}
    assert {"fiqh-101", "aqeedah-intro"} <= slugs
    d = api().get("/api/catalog/listings/fiqh-101/")
    assert d.status_code == 200
    assert d.json()["batches"][0]["seats_left"] == 2
    assert api().get("/api/catalog/listings/?price=free").json()["results"][0]["slug"] == "aqeedah-intro"


def test_free_course_auto_enrolls(api, student_a, setup):
    r = apply(api(student_a), setup["free"], setup["free_offering"])
    assert r.status_code == 201, r.content
    assert r.json()["status"] == "approved"
    enr = CourseEnrollment.objects.get(student=student_a, course_offering=setup["free_offering"])
    assert enr.status == "active" and enr.enrollment_source == "self"


def test_duplicate_and_already_enrolled(api, student_a, setup):
    c = api(student_a)
    assert apply(c, setup["paid"], setup["offering"]).status_code == 201
    assert apply(c, setup["paid"], setup["offering"]).status_code == 400
    apply(c, setup["free"], setup["free_offering"])
    assert apply(c, setup["free"], setup["free_offering"]).status_code == 400


def test_capacity(api, inst_a, student_a, other_student, setup):
    assert apply(api(student_a), setup["free"], setup["free_offering"]).status_code == 201
    r = apply(api(other_student), setup["free"], setup["free_offering"])
    assert r.status_code == 400
    assert "full" in str(r.content)


def test_coupon_math(api, admin_a, student_a, setup):
    Coupon.objects.create(institution=setup["paid"].institution, code="HALF", discount_type="percent", value=Decimal("50"))
    Coupon.objects.create(institution=setup["paid"].institution, code="BIG", discount_type="fixed", value=Decimal("5000"))
    c = api(student_a)
    r = c.post("/api/catalog/coupons/validate/", {"code": "half", "listing": "fiqh-101"}, format="json")
    assert r.json()["amount_due"] == "500.00" and r.json()["discount"] == "500.00"
    r = c.post("/api/catalog/coupons/validate/", {"code": "BIG", "listing": "fiqh-101"}, format="json")
    assert r.json()["amount_due"] == "0.00"
    r = c.post("/api/catalog/coupons/validate/", {"code": "NOPE", "listing": "fiqh-101"}, format="json")
    assert r.json()["valid"] is False
    r = apply(c, setup["paid"], setup["offering"], coupon_code="HALF")
    assert r.json()["amount_due"] == "500.00"


def test_coupon_max_uses(api, student_a, other_student, setup):
    Coupon.objects.create(institution=setup["paid"].institution, code="ONE", discount_type="fixed",
                          value=Decimal("100"), max_uses=1)
    assert apply(api(student_a), setup["paid"], setup["offering"], coupon_code="ONE").status_code == 201
    assert apply(api(other_student), setup["paid"], setup["offering"], coupon_code="ONE").status_code == 400


def test_payment_verification_enrolls(api, admin_a, student_a, setup):
    setup["paid"].requires_approval = False
    setup["paid"].save()
    c = api(student_a)
    req_id = apply(c, setup["paid"], setup["offering"]).json()["id"]
    r = c.post(f"/api/catalog/requests/{req_id}/pay/",
               {"method": "bkash", "amount": "1000", "reference": "TRX123", "payer_phone": "01700000000"}, format="json")
    assert r.status_code == 201, r.content
    pay_id = r.json()["id"]
    # same trx id cannot be reused
    assert c.post(f"/api/catalog/requests/{req_id}/pay/",
                  {"method": "bkash", "amount": "1000", "reference": "TRX123"}, format="json").status_code == 400
    # student can't verify
    assert c.post(f"/api/catalog/payments/{pay_id}/verify/").status_code == 403
    r = api(admin_a).post(f"/api/catalog/payments/{pay_id}/verify/")
    assert r.status_code == 200, r.content
    p = ManualPayment.objects.get(pk=pay_id)
    assert p.status == "verified" and p.verified_at and p.receipt_number.endswith("00001")
    assert EnrollmentRequest.objects.get(pk=req_id).status == "approved"
    assert CourseEnrollment.objects.filter(student=student_a, course_offering=setup["offering"], status="active").exists()
    assert c.get(f"/api/catalog/payments/{pay_id}/receipt/").status_code == 200


def test_approval_needs_payment_then_approves(api, admin_a, student_a, setup):
    req_id = apply(api(student_a), setup["paid"], setup["offering"]).json()["id"]
    admin = api(admin_a)
    assert admin.post(f"/api/catalog/requests/{req_id}/approve/").status_code == 400
    r = admin.post("/api/catalog/payments/record/",
                   {"enrollment_request": req_id, "method": "cash", "amount": "1000"}, format="json")
    assert r.status_code == 201, r.content
    # requires_approval=True: payment alone auto-approves a recorded walk-in when fully paid
    assert EnrollmentRequest.objects.get(pk=req_id).status == "approved"


def test_student_cannot_approve_self(api, admin_a, setup):
    # an admin applying for themselves cannot approve their own request
    req = apply(api(admin_a), setup["free"], setup["free_offering"])
    setup["free"].requires_approval = True
    setup["free"].save()
    listing = setup["paid"]
    r = apply(api(admin_a), listing, setup["offering"])
    req_id = r.json()["id"]
    assert api(admin_a).post(f"/api/catalog/requests/{req_id}/reject/").status_code == 403
    assert req.status_code == 201


def test_cross_institution_denied(api, admin_b, inst_b, setup):
    outsider = make_user("student_b", "student", inst_b)
    assert apply(api(outsider), setup["paid"], setup["offering"]).status_code == 403
    student = make_user("student_in_a", "student", setup["paid"].institution)
    req_id = apply(api(student), setup["paid"], setup["offering"]).json()["id"]
    assert api(admin_b).post(f"/api/catalog/requests/{req_id}/reject/").status_code == 404
    assert api(admin_b).get("/api/catalog/requests/").json()["results"] == []
    assert api(admin_b).patch(f"/api/catalog/manage/listings/{setup['paid'].pk}/", {"price": "1"}, format="json").status_code == 404


def test_cancel_own_pending(api, student_a, other_student, setup):
    req_id = apply(api(student_a), setup["paid"], setup["offering"]).json()["id"]
    assert api(other_student).post(f"/api/catalog/requests/{req_id}/cancel/").status_code == 404
    r = api(student_a).post(f"/api/catalog/requests/{req_id}/cancel/")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    # can re-apply after cancelling
    assert apply(api(student_a), setup["paid"], setup["offering"]).status_code == 201


def test_reject_notifies_and_logs(api, admin_a, student_a, setup):
    from analytics.models import AuditLog
    from engagement.models import Notification

    req_id = apply(api(student_a), setup["paid"], setup["offering"]).json()["id"]
    r = api(admin_a).post(f"/api/catalog/requests/{req_id}/reject/", {"reason": "Incomplete"}, format="json")
    assert r.status_code == 200
    assert Notification.objects.filter(recipient=student_a, kind="enrollment_rejected").exists()
    assert AuditLog.objects.filter(action="enrollment_request.reject").exists()


def test_manage_requires_catalog_manage(api, student_a, admin_a, setup):
    assert api(student_a).get("/api/catalog/manage/listings/").status_code == 403
    assert api(admin_a).get("/api/catalog/manage/listings/").status_code == 200
    r = api(admin_a).post("/api/catalog/payment-instructions/",
                          {"method": "bkash", "account_number": "01711111111", "account_type": "personal"}, format="json")
    assert r.status_code == 201, r.content
    assert len(api(student_a).get("/api/catalog/payment-instructions/").json()) == 1
    assert api(student_a).post("/api/catalog/payment-instructions/", {"method": "nagad"}, format="json").status_code == 403
