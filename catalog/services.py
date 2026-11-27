"""Enrollment / payment workflow. Views stay thin; every state change lives here."""
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from academics.models import CourseEnrollment, CourseOffering
from accounts.scoping import is_platform_admin
from analytics.audit import log_action
from engagement.services import notify

from .models import (
    SEAT_STATUSES, ZERO, Coupon, EnrollmentRequest, ManualPayment, ReceiptCounter,
)

ENROLLED_STATUSES = ("pending", "active", "completed")
MY_ENROLLMENTS_LINK = "/my-enrollments"


def _taka(amount):
    """Human-friendly taka amount for notifications: 900 -> "৳900", 1250.5 -> "৳1,250.50"."""
    q = f"{amount:,.2f}"
    return "৳" + (q[:-3] if q.endswith(".00") else q)


def _course_title(req):
    return req.course_offering.course.title


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------

def find_coupon(code, listing):
    code = (code or "").strip().upper()
    if not code:
        return None
    return Coupon.objects.filter(institution_id=listing.institution_id, code=code).first()


def quote(listing, coupon_code=""):
    """Price breakdown for a listing with an optional coupon. Raises ValidationError on a bad coupon."""
    list_price = listing.effective_price
    coupon = None
    discount = ZERO
    if coupon_code and list_price > ZERO:
        coupon = find_coupon(coupon_code, listing)
        if coupon is None:
            raise ValidationError({"coupon_code": "This coupon code is not valid."})
        error = coupon.check_usable(listing)
        if error:
            raise ValidationError({"coupon_code": error})
        discount = coupon.discount_for(list_price)
    return {
        "list_price": list_price,
        "discount": discount,
        "amount_due": max(list_price - discount, ZERO),
        "coupon": coupon,
    }


# ---------------------------------------------------------------------------
# Capacity + enrollment creation
# ---------------------------------------------------------------------------

def _lock_and_check_capacity(offering_id, student_id):
    """Row-lock the offering and make sure a seat is free (same rule as academics)."""
    offering = CourseOffering.objects.select_for_update().get(pk=offering_id)
    if offering.max_students:
        taken = offering.enrollments.filter(status__in=SEAT_STATUSES).exclude(student_id=student_id).count()
        if taken >= offering.max_students:
            raise ValidationError({"detail": "This batch is full."})
    return offering


def _enroll(req, actor):
    """Create (or reactivate) the CourseEnrollment for an approved request. Call inside a transaction."""
    _lock_and_check_capacity(req.course_offering_id, req.student_id)
    enrollment = CourseEnrollment.objects.filter(course_offering_id=req.course_offering_id, student_id=req.student_id).first()
    if enrollment is None:
        enrollment = CourseEnrollment.objects.create(
            course_offering_id=req.course_offering_id,
            student_id=req.student_id,
            status="active",
            enrollment_source="self",
            created_by=actor,
            updated_by=actor,
            remarks=f"Catalog request #{req.pk}",
        )
    elif enrollment.status not in ("active", "completed"):
        enrollment.status = "active"
        enrollment.enrollment_source = "self"
        enrollment.updated_by = actor
        enrollment.save(update_fields=["status", "enrollment_source", "updated_by", "updated_at"])
    return enrollment


# ---------------------------------------------------------------------------
# Student actions
# ---------------------------------------------------------------------------

def apply(student, listing, offering, coupon_code="", note=""):
    if not listing.is_published or not listing.enrollment_open:
        raise ValidationError({"detail": "Enrollment for this course is closed."})
    if not is_platform_admin(student) and student.institution_id != listing.institution_id:
        raise PermissionDenied("This course belongs to another institution.")
    if offering.pk not in set(listing.open_offerings().values_list("pk", flat=True)):
        raise ValidationError({"course_offering": "This batch is not open for enrollment."})

    if CourseEnrollment.objects.filter(
        course_offering=offering, student=student, status__in=ENROLLED_STATUSES
    ).exists():
        raise ValidationError({"detail": "You are already enrolled in this batch."})
    if EnrollmentRequest.objects.filter(
        course_offering=offering, student=student, status__in=EnrollmentRequest.OPEN_STATUSES
    ).exists():
        raise ValidationError({"detail": "You have already applied for this batch."})

    with transaction.atomic():
        # Capacity is re-checked at approval; this stops hopeless applications.
        _lock_and_check_capacity(offering.pk, student.pk)
        price = quote(listing, coupon_code)
        if price["coupon"] is not None:
            Coupon.objects.select_for_update().filter(pk=price["coupon"].pk).first()
            error = price["coupon"].check_usable(listing)
            if error:
                raise ValidationError({"coupon_code": error})
        req = EnrollmentRequest.objects.create(
            institution_id=listing.institution_id,
            student=student,
            listing=listing,
            course_offering=offering,
            list_price=price["list_price"],
            discount=price["discount"],
            amount_due=price["amount_due"],
            coupon=price["coupon"],
            coupon_code=price["coupon"].code if price["coupon"] else "",
            note=note or "",
        )
        if req.amount_due <= ZERO and not listing.requires_approval:
            req.enrollment = _enroll(req, student)
            req.status = EnrollmentRequest.STATUS_APPROVED
            req.reviewed_at = timezone.now()
            req.decision_reason = "Free course - enrolled automatically."
            req.save()
    if req.status == EnrollmentRequest.STATUS_APPROVED:
        notify(student, "enrollment_approved", f"You're enrolled in {_course_title(req)}",
               link=MY_ENROLLMENTS_LINK, data={"request": req.pk})
    return req


def cancel(student, req):
    if req.student_id != student.pk:
        raise PermissionDenied("You can only cancel your own requests.")
    if req.status != EnrollmentRequest.STATUS_PENDING:
        raise ValidationError({"detail": "Only pending requests can be cancelled."})
    if req.payments.filter(status=ManualPayment.STATUS_VERIFIED).exists():
        raise ValidationError({"detail": "A verified payment exists; contact the office to cancel."})
    req.status = EnrollmentRequest.STATUS_CANCELLED
    req.save(update_fields=["status", "updated_at"])
    req.payments.filter(status=ManualPayment.STATUS_PENDING).update(
        status=ManualPayment.STATUS_REJECTED, rejection_reason="Request cancelled by student."
    )
    return req


def submit_payment(student, req, data, proof=None):
    if req.student_id != student.pk:
        raise PermissionDenied("You can only pay for your own requests.")
    if req.status != EnrollmentRequest.STATUS_PENDING:
        raise ValidationError({"detail": "This request is not awaiting payment."})
    if req.amount_due <= ZERO:
        raise ValidationError({"detail": "This course is free - no payment needed."})
    if req.payments.filter(status=ManualPayment.STATUS_PENDING).exists():
        raise ValidationError({"detail": "A payment is already waiting for verification."})
    _ensure_unique_reference(req.institution_id, data.get("method"), data.get("reference"))
    return ManualPayment.objects.create(
        institution_id=req.institution_id,
        enrollment_request=req,
        student=student,
        recorded_by=student,
        proof=proof,
        **data,
    )


def _ensure_unique_reference(institution_id, method, reference):
    reference = (reference or "").strip()
    if not reference or method == "cash":
        return
    if ManualPayment.objects.filter(
        institution_id=institution_id, method=method, reference__iexact=reference
    ).exclude(status=ManualPayment.STATUS_REJECTED).exists():
        raise ValidationError({"reference": "This transaction reference has already been submitted."})


# ---------------------------------------------------------------------------
# Staff actions
# ---------------------------------------------------------------------------

def _ensure_not_self(actor, student_id):
    if actor.pk == student_id:
        raise PermissionDenied("You cannot review your own enrollment or payment.")


def _next_receipt_number(institution):
    counter, _ = ReceiptCounter.objects.get_or_create(institution=institution)
    counter = ReceiptCounter.objects.select_for_update().get(pk=counter.pk)
    counter.last_number += 1
    counter.save(update_fields=["last_number"])
    year = timezone.localdate().year
    return f"{institution.code}-{year}-{counter.last_number:05d}"


def approve(actor, req, reason="", request=None, notify_student=True):
    _ensure_not_self(actor, req.student_id)
    if req.status != EnrollmentRequest.STATUS_PENDING:
        raise ValidationError({"detail": "Only pending requests can be approved."})
    if not req.is_paid:
        raise ValidationError({"detail": "The full payment has not been verified yet."})
    with transaction.atomic():
        req = EnrollmentRequest.objects.select_for_update().get(pk=req.pk)
        if req.status != EnrollmentRequest.STATUS_PENDING:
            raise ValidationError({"detail": "Only pending requests can be approved."})
        req.enrollment = _enroll(req, actor)
        req.status = EnrollmentRequest.STATUS_APPROVED
        req.reviewed_by = actor
        req.reviewed_at = timezone.now()
        req.decision_reason = reason or ""
        req.save()
    log_action(actor, "enrollment_request.approve", target=req, request=request, institution=req.institution,
               summary=f"Approved {req.student} for {req.course_offering}")
    if notify_student:
        notify(req.student, "enrollment_approved", f"You're enrolled in {_course_title(req)}",
               body=reason or "", link=MY_ENROLLMENTS_LINK, data={"request": req.pk}, email=True)
    return req


def reject(actor, req, reason="", request=None):
    _ensure_not_self(actor, req.student_id)
    if req.status != EnrollmentRequest.STATUS_PENDING:
        raise ValidationError({"detail": "Only pending requests can be rejected."})
    req.status = EnrollmentRequest.STATUS_REJECTED
    req.reviewed_by = actor
    req.reviewed_at = timezone.now()
    req.decision_reason = reason or ""
    req.save()
    log_action(actor, "enrollment_request.reject", target=req, request=request, institution=req.institution,
               summary=f"Rejected {req.student} for {req.course_offering}", changes={"reason": reason})
    notify(req.student, "enrollment_rejected", f"Enrollment request for {_course_title(req)} was not approved",
           body=reason or "", link=MY_ENROLLMENTS_LINK, data={"request": req.pk}, email=True)
    return req


def verify_payment(actor, payment, request=None, auto_approve=True):
    _ensure_not_self(actor, payment.student_id)
    if payment.status != ManualPayment.STATUS_PENDING:
        raise ValidationError({"detail": "Only pending payments can be verified."})
    with transaction.atomic():
        payment = ManualPayment.objects.select_for_update().get(pk=payment.pk)
        if payment.status != ManualPayment.STATUS_PENDING:
            raise ValidationError({"detail": "Only pending payments can be verified."})
        payment.status = ManualPayment.STATUS_VERIFIED
        payment.verified_at = timezone.now()
        payment.verified_by = actor
        payment.receipt_number = _next_receipt_number(payment.institution)
        payment.save()
    log_action(actor, "payment.verify", target=payment, request=request, institution=payment.institution,
               summary=f"Verified {payment.amount} BDT ({payment.method} {payment.reference}) from {payment.student}")
    notify(payment.student, "payment_recorded", f"Payment of {_taka(payment.amount)} verified",
           body=f"Receipt {payment.receipt_number}", link=MY_ENROLLMENTS_LINK,
           data={"payment": payment.pk, "status": "verified"}, email=True)

    req = payment.enrollment_request
    if auto_approve and req is not None and req.status == EnrollmentRequest.STATUS_PENDING and req.is_paid:
        listing = req.listing
        if listing is None or not listing.requires_approval:
            approve(actor, req, request=request)
    return payment


def reject_payment(actor, payment, reason="", request=None):
    _ensure_not_self(actor, payment.student_id)
    if payment.status != ManualPayment.STATUS_PENDING:
        raise ValidationError({"detail": "Only pending payments can be rejected."})
    payment.status = ManualPayment.STATUS_REJECTED
    payment.rejection_reason = reason or ""
    payment.verified_by = actor
    payment.save()
    log_action(actor, "payment.reject", target=payment, request=request, institution=payment.institution,
               summary=f"Rejected payment {payment.reference} from {payment.student}", changes={"reason": reason})
    notify(payment.student, "payment_recorded", "Payment could not be verified",
           body=reason or "", link=MY_ENROLLMENTS_LINK, data={"payment": payment.pk, "status": "rejected"}, email=True)
    return payment


def record_payment(actor, *, student, institution, data, req=None, approve_when_paid=True, request=None):
    """Staff records a walk-in (usually cash) payment; it is verified immediately."""
    _ensure_not_self(actor, student.pk)
    _ensure_unique_reference(institution.pk, data.get("method"), data.get("reference"))
    with transaction.atomic():
        payment = ManualPayment.objects.create(
            institution=institution,
            enrollment_request=req,
            student=student,
            recorded_by=actor,
            status=ManualPayment.STATUS_VERIFIED,
            verified_at=timezone.now(),
            verified_by=actor,
            receipt_number=_next_receipt_number(institution),
            **data,
        )
    log_action(actor, "payment.record", target=payment, request=request, institution=institution,
               summary=f"Recorded {payment.amount} BDT {payment.method} from {student}")
    notify(student, "payment_recorded", f"Payment of {_taka(payment.amount)} received",
           body=f"Receipt {payment.receipt_number}", link=MY_ENROLLMENTS_LINK,
           data={"payment": payment.pk, "status": "verified"})
    if approve_when_paid and req is not None and req.status == EnrollmentRequest.STATUS_PENDING and req.is_paid:
        approve(actor, req, request=request)
    return payment


def bulk_approve(actor, requests, request=None):
    approved, failed = [], []
    for req in requests:
        try:
            approve(actor, req, request=request)
            approved.append(req.pk)
        except (ValidationError, PermissionDenied) as exc:
            detail = getattr(exc, "detail", str(exc))
            if isinstance(detail, dict):
                detail = next(iter(detail.values()))
            if isinstance(detail, list):
                detail = detail[0]
            failed.append({"id": req.pk, "error": str(detail)})
    return {"approved": approved, "failed": failed}


def money(value) -> str:
    return f"{Decimal(value or 0):.2f}"
