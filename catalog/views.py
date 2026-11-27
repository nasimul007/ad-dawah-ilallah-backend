import csv

from django.db.models import Count, Q, Sum
from django.http import HttpResponse, HttpResponseRedirect
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework.response import Response

from academics.models import CourseOffering
from accounts.models import User
from accounts.scoping import is_platform_admin
from analytics.audit import log_action
from files.models import FileUpload

from . import services
from .models import CourseListing, Coupon, EnrollmentRequest, ManualPayment, PaymentInstruction
from .serializers import (
    ApplySerializer, CouponSerializer, EnrollmentRequestSerializer, ListingManageSerializer,
    ManualPaymentSerializer, PaymentInstructionSerializer, PaymentSubmitSerializer, PublicListingDetailSerializer,
    PublicListingSerializer, ReasonSerializer, RecordPaymentSerializer,
)

CATALOG_MANAGE = "CATALOG_MANAGE"
ENROLLMENT_REVIEW = "ENROLLMENT_REVIEW"
BILLING_VIEW = "BILLING_VIEW"
BILLING_RECORD = "BILLING_RECORD_PAYMENTS"


def _has(user, *codes):
    return bool(user and user.is_authenticated and any(user.has_permission_code(c) for c in codes))


def _institution_filter(qs, user, field="institution"):
    """Platform admins see everything; everyone else only their own institution."""
    if is_platform_admin(user):
        return qs
    if not user.institution_id:
        return qs.none()
    return qs.filter(**{f"{field}_id": user.institution_id})


def _caller_institution(user, chosen=None):
    if chosen is not None and is_platform_admin(user):
        return chosen
    if user.institution_id is None:
        raise ValidationError({"institution": "Your account is not assigned to an institution."})
    return user.institution


class HasAnyCode(BasePermission):
    """`view.permission_codes` (per action, or "*") - any one of the codes passes."""

    def has_permission(self, request, view):
        codes = getattr(view, "permission_codes", {})
        needed = codes.get(view.action, codes.get("*"))
        if needed is None:
            return True
        return _has(request.user, *needed)


# ---------------------------------------------------------------------------
# Public catalog (AllowAny)
# ---------------------------------------------------------------------------

class PublicListingViewSet(viewsets.ReadOnlyModelViewSet):
    """GET /api/catalog/listings/ and /api/catalog/listings/<slug>/"""

    permission_classes = [AllowAny]
    authentication_classes = []  # public; never 401 on a stale cookie
    lookup_field = "slug"
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["course__title", "course__code", "headline", "summary", "course__category"]
    ordering_fields = ["order", "price", "created_at"]

    def get_queryset(self):
        qs = (
            CourseListing.objects.filter(is_published=True, course__is_active=True)
            .select_related("course", "public_course", "institution")
            .prefetch_related("course__instructors", "offerings")
        )
        p = self.request.query_params
        if p.get("category"):
            qs = qs.filter(Q(course__category__iexact=p["category"]) | Q(public_course__category__iexact=p["category"]))
        if p.get("level"):
            qs = qs.filter(Q(course__level__iexact=p["level"]) | Q(public_course__level__iexact=p["level"]))
        price = p.get("price")
        if price == "free":
            qs = qs.filter(Q(is_free=True) | Q(price__lte=0))
        elif price == "paid":
            qs = qs.filter(is_free=False, price__gt=0)
        if p.get("featured") in ("1", "true"):
            qs = qs.filter(featured=True)
        if p.get("public_course"):
            qs = qs.filter(public_course_id=p["public_course"])
        if p.get("institution"):
            qs = qs.filter(institution_id=p["institution"])
        return qs

    def get_serializer_class(self):
        return PublicListingDetailSerializer if self.action == "retrieve" else PublicListingSerializer

    @action(detail=False, methods=["get"])
    def facets(self, request):
        qs = CourseListing.objects.filter(is_published=True, course__is_active=True).select_related("course", "public_course")
        categories, levels = set(), set()
        for listing in qs:
            cat = listing.course.category or (listing.public_course.category if listing.public_course else "")
            lvl = listing.course.level or (listing.public_course.level if listing.public_course else "")
            if cat:
                categories.add(cat)
            if lvl:
                levels.add(lvl)
        return Response({"categories": sorted(categories), "levels": sorted(levels)})


# ---------------------------------------------------------------------------
# Catalog management (CATALOG_MANAGE)
# ---------------------------------------------------------------------------

class ListingManageViewSet(viewsets.ModelViewSet):
    serializer_class = ListingManageSerializer
    permission_classes = [IsAuthenticated, HasAnyCode]
    permission_codes = {"*": [CATALOG_MANAGE]}
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["slug", "course__title", "course__code", "headline"]
    ordering_fields = ["order", "created_at", "price"]

    def get_queryset(self):
        qs = CourseListing.objects.select_related("course", "public_course").prefetch_related("offerings")
        return _institution_filter(qs, self.request.user).order_by("-featured", "order", "id")

    def perform_create(self, serializer):
        course = serializer.validated_data["course"]
        listing = serializer.save(institution_id=course.institution_id, created_by=self.request.user, updated_by=self.request.user)
        log_action(self.request.user, "catalog.listing.create", target=listing, request=self.request,
                   summary=f"Listed {course.code} at {listing.effective_price} BDT")

    def perform_update(self, serializer):
        before = {"price": str(serializer.instance.price), "is_published": serializer.instance.is_published}
        listing = serializer.save(updated_by=self.request.user)
        log_action(self.request.user, "catalog.listing.update", target=listing, request=self.request,
                   summary=f"Updated listing {listing.slug}",
                   changes={"before": before, "after": {"price": str(listing.price), "is_published": listing.is_published}})

    def perform_destroy(self, instance):
        log_action(self.request.user, "catalog.listing.delete", target=instance, request=self.request,
                   summary=f"Deleted listing {instance.slug}")
        instance.delete()

    @action(detail=False, methods=["get"], url_path="course-options")
    def course_options(self, request):
        """Courses (with their batches) the caller may list - avoids needing COURSES_VIEW."""
        from academics.models import Course

        courses = _institution_filter(Course.objects.all(), request.user).prefetch_related("offerings__academic_term")
        listed = dict(CourseListing.objects.values_list("course_id", "id"))
        return Response([
            {
                "id": c.pk, "code": c.code, "title": c.title, "listing": listed.get(c.pk),
                "offerings": [
                    {"id": o.pk, "label": f"{o.academic_term.name}{' · ' + o.section_code if o.section_code else ''}",
                     "status": o.status, "start_date": o.start_date, "max_students": o.max_students}
                    for o in c.offerings.all()
                ],
            }
            for c in courses.order_by("title")
        ])


class PaymentInstructionViewSet(viewsets.ModelViewSet):
    """Students read their institution's active accounts; CATALOG_MANAGE edits them."""

    serializer_class = PaymentInstructionSerializer
    permission_classes = [IsAuthenticated, HasAnyCode]
    permission_codes = {
        "create": [CATALOG_MANAGE], "update": [CATALOG_MANAGE], "partial_update": [CATALOG_MANAGE],
        "destroy": [CATALOG_MANAGE],
    }
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        qs = PaymentInstruction.objects.all()
        if is_platform_admin(user) and self.request.query_params.get("institution"):
            qs = qs.filter(institution_id=self.request.query_params["institution"])
        else:
            qs = _institution_filter(qs, user)
        if not _has(user, CATALOG_MANAGE) or self.request.query_params.get("active") == "1":
            qs = qs.filter(is_active=True)
        return qs

    def perform_create(self, serializer):
        obj = serializer.save(institution=_caller_institution(self.request.user))
        log_action(self.request.user, "catalog.payment_instruction.create", target=obj, request=self.request,
                   summary=f"Added {obj.get_method_display()} account {obj.account_number}")

    def perform_update(self, serializer):
        obj = serializer.save()
        log_action(self.request.user, "catalog.payment_instruction.update", target=obj, request=self.request,
                   summary=f"Updated {obj.get_method_display()} account {obj.account_number}")

    def perform_destroy(self, instance):
        log_action(self.request.user, "catalog.payment_instruction.delete", target=instance, request=self.request,
                   summary=f"Removed {instance.get_method_display()} account {instance.account_number}")
        instance.delete()


class CouponViewSet(viewsets.ModelViewSet):
    serializer_class = CouponSerializer
    permission_classes = [IsAuthenticated, HasAnyCode]
    permission_codes = {"*": [CATALOG_MANAGE], "validate": None}
    filter_backends = [SearchFilter]
    search_fields = ["code", "description"]

    def get_queryset(self):
        return _institution_filter(Coupon.objects.select_related("listing"), self.request.user)

    def perform_create(self, serializer):
        obj = serializer.save(institution=_caller_institution(self.request.user), created_by=self.request.user)
        log_action(self.request.user, "catalog.coupon.create", target=obj, request=self.request,
                   summary=f"Created coupon {obj.code}")

    def perform_update(self, serializer):
        obj = serializer.save()
        log_action(self.request.user, "catalog.coupon.update", target=obj, request=self.request,
                   summary=f"Updated coupon {obj.code}")

    def perform_destroy(self, instance):
        log_action(self.request.user, "catalog.coupon.delete", target=instance, request=self.request,
                   summary=f"Deleted coupon {instance.code}")
        instance.delete()

    @action(detail=False, methods=["post"])
    def validate(self, request):
        """POST {code, listing: <slug>} -> price breakdown. Any logged-in user."""
        slug = request.data.get("listing")
        listing = CourseListing.objects.filter(slug=slug, is_published=True).first()
        if listing is None:
            raise NotFound("Course not found.")
        try:
            q = services.quote(listing, request.data.get("code", ""))
        except ValidationError as exc:
            detail = exc.detail.get("coupon_code") if isinstance(exc.detail, dict) else exc.detail
            message = detail[0] if isinstance(detail, list) else detail
            return Response({"valid": False, "message": str(message)}, status=status.HTTP_200_OK)
        return Response({
            "valid": q["coupon"] is not None,
            "code": q["coupon"].code if q["coupon"] else "",
            "list_price": services.money(q["list_price"]),
            "discount": services.money(q["discount"]),
            "amount_due": services.money(q["amount_due"]),
            "message": "",
        })


# ---------------------------------------------------------------------------
# Enrollment requests
# ---------------------------------------------------------------------------

class EnrollmentRequestViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                               viewsets.GenericViewSet):
    """
    Students: create (apply), list/retrieve their own, cancel, pay.
    Staff with ENROLLMENT_REVIEW: list the institution queue, approve/reject/bulk-approve.
    """

    serializer_class = EnrollmentRequestSerializer
    permission_classes = [IsAuthenticated, HasAnyCode]
    permission_codes = {"approve": [ENROLLMENT_REVIEW], "reject": [ENROLLMENT_REVIEW], "bulk_approve": [ENROLLMENT_REVIEW]}
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["student__full_name", "student__username", "student__phone", "course_offering__course__title",
                     "payments__reference"]
    ordering_fields = ["created_at", "amount_due"]

    def _is_staff_view(self):
        return _has(self.request.user, ENROLLMENT_REVIEW) and self.request.query_params.get("mine") != "1"

    def get_queryset(self):
        user = self.request.user
        qs = EnrollmentRequest.objects.select_related(
            "student", "listing", "listing__course", "course_offering", "course_offering__course",
            "course_offering__academic_term", "reviewed_by", "institution",
        ).prefetch_related("payments", "payments__student", "payments__recorded_by", "payments__verified_by")
        if self._is_staff_view() or self.action in ("approve", "reject", "bulk_approve"):
            qs = _institution_filter(qs, user)
        else:
            qs = qs.filter(student=user)
        p = self.request.query_params
        if p.get("status"):
            qs = qs.filter(status__in=p["status"].split(","))
        if p.get("payment") == "submitted":
            qs = qs.filter(payments__status=ManualPayment.STATUS_PENDING)
        if p.get("listing"):
            qs = qs.filter(listing__slug=p["listing"])
        if p.get("course_offering"):
            qs = qs.filter(course_offering_id=p["course_offering"])
        return qs.distinct()

    def create(self, request, *args, **kwargs):
        s = ApplySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        req = services.apply(
            request.user, s.validated_data["listing"], s.validated_data["course_offering"],
            coupon_code=s.validated_data.get("coupon_code", ""), note=s.validated_data.get("note", ""),
        )
        return Response(self.get_serializer(req).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        req = self.get_object()
        services.cancel(request.user, req)
        return Response(self.get_serializer(req).data)

    @action(detail=True, methods=["post"])
    def pay(self, request, pk=None):
        req = self.get_object()
        s = PaymentSubmitSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = dict(s.validated_data)
        proof_id = data.pop("proof", None)
        proof = None
        if proof_id:
            proof = FileUpload.objects.filter(pk=proof_id, owner=request.user, used_for="payment_proof").first()
            if proof is None:
                raise ValidationError({"proof": "Upload not found."})
        payment = services.submit_payment(request.user, req, data, proof=proof)
        return Response(ManualPaymentSerializer(payment, context={"request": request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        req = self.get_object()
        s = ReasonSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        req = services.approve(request.user, req, reason=s.validated_data["reason"], request=request)
        return Response(self.get_serializer(req).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        req = self.get_object()
        s = ReasonSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        req = services.reject(request.user, req, reason=s.validated_data["reason"], request=request)
        return Response(self.get_serializer(req).data)

    @action(detail=False, methods=["post"], url_path="bulk-approve")
    def bulk_approve(self, request):
        ids = request.data.get("ids") or []
        if not isinstance(ids, list) or not ids:
            raise ValidationError({"ids": "Select at least one request."})
        reqs = list(self.get_queryset().filter(pk__in=ids[:200]))
        return Response(services.bulk_approve(request.user, reqs, request=request))

    @action(detail=False, methods=["get"])
    def summary(self, request):
        if not _has(request.user, ENROLLMENT_REVIEW):
            raise PermissionDenied()
        qs = _institution_filter(EnrollmentRequest.objects.all(), request.user)
        counts = dict(qs.values_list("status").annotate(n=Count("id")))
        awaiting = qs.filter(status="pending", payments__status=ManualPayment.STATUS_PENDING).distinct().count()
        return Response({
            "pending": counts.get("pending", 0), "approved": counts.get("approved", 0),
            "rejected": counts.get("rejected", 0), "cancelled": counts.get("cancelled", 0),
            "payments_to_verify": awaiting,
        })


# ---------------------------------------------------------------------------
# Payments ledger
# ---------------------------------------------------------------------------

class ManualPaymentViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    serializer_class = ManualPaymentSerializer
    permission_classes = [IsAuthenticated, HasAnyCode]
    permission_codes = {
        "verify": [ENROLLMENT_REVIEW], "reject": [ENROLLMENT_REVIEW],
        "record": [ENROLLMENT_REVIEW, BILLING_RECORD],
        "export": [ENROLLMENT_REVIEW, BILLING_VIEW], "summary": [ENROLLMENT_REVIEW, BILLING_VIEW],
        "students": [ENROLLMENT_REVIEW, BILLING_RECORD],
    }
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["reference", "receipt_number", "student__full_name", "student__username", "payer_phone"]
    ordering_fields = ["created_at", "amount", "verified_at"]

    def _staff(self):
        return _has(self.request.user, ENROLLMENT_REVIEW, BILLING_VIEW, BILLING_RECORD) and self.request.query_params.get("mine") != "1"

    def get_queryset(self):
        user = self.request.user
        qs = ManualPayment.objects.select_related(
            "student", "recorded_by", "verified_by", "institution", "enrollment_request__course_offering__course",
            "enrollment_request__course_offering__academic_term",
        )
        if self._staff() or self.action in ("verify", "reject", "export", "summary"):
            qs = _institution_filter(qs, user)
        else:
            qs = qs.filter(student=user)
        return self._apply_filters(qs)

    def _apply_filters(self, qs):
        p = self.request.query_params
        if p.get("status"):
            qs = qs.filter(status__in=p["status"].split(","))
        if p.get("method"):
            qs = qs.filter(method__in=p["method"].split(","))
        if p.get("student"):
            qs = qs.filter(student_id=p["student"])
        start = parse_date(p.get("date_from", "") or "")
        end = parse_date(p.get("date_to", "") or "")
        if start:
            qs = qs.filter(created_at__date__gte=start)
        if end:
            qs = qs.filter(created_at__date__lte=end)
        return qs

    @action(detail=True, methods=["post"])
    def verify(self, request, pk=None):
        payment = services.verify_payment(request.user, self.get_object(), request=request)
        payment.refresh_from_db()
        return Response(self.get_serializer(payment).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        s = ReasonSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        payment = services.reject_payment(request.user, self.get_object(), reason=s.validated_data["reason"], request=request)
        return Response(self.get_serializer(payment).data)

    @action(detail=False, methods=["post"])
    def record(self, request):
        """Walk-in payment recorded by staff: verified immediately, enrolls when fully paid."""
        s = RecordPaymentSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = dict(s.validated_data)
        req = data.pop("enrollment_request", None)
        student = data.pop("student", None)
        data.pop("proof", None)
        listing_slug = request.data.get("listing")
        offering_id = request.data.get("course_offering")
        user = request.user

        if req is not None:
            if not is_platform_admin(user) and req.institution_id != user.institution_id:
                raise NotFound("Request not found.")
            student = req.student
        elif student is None:
            raise ValidationError({"student": "Choose a student."})

        if not is_platform_admin(user) and student.institution_id != user.institution_id:
            raise ValidationError({"student": "This student belongs to another institution."})

        if req is None and listing_slug and offering_id:
            listing = CourseListing.objects.filter(slug=listing_slug).first()
            offering = CourseOffering.objects.filter(pk=offering_id).first()
            if listing is None or offering is None:
                raise ValidationError({"listing": "Choose a course and batch."})
            if not is_platform_admin(user) and listing.institution_id != user.institution_id:
                raise ValidationError({"listing": "This course belongs to another institution."})
            existing = EnrollmentRequest.objects.filter(
                student=student, course_offering=offering, status="pending"
            ).first()
            req = existing or services.apply(student, listing, offering, coupon_code=request.data.get("coupon_code", ""))

        institution = req.institution if req is not None else _caller_institution(user, student.institution)
        payment = services.record_payment(user, student=student, institution=institution, data=data, req=req, request=request)
        payment.refresh_from_db()
        return Response(self.get_serializer(payment).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"])
    def students(self, request):
        """Student lookup for the record-payment dialog (institution scoped)."""
        q = (request.query_params.get("q") or "").strip()
        qs = _institution_filter(User.objects.filter(is_active=True), request.user)
        if q:
            qs = qs.filter(Q(full_name__icontains=q) | Q(username__icontains=q) | Q(phone__icontains=q) | Q(email__icontains=q))
        return Response([
            {"id": u.pk, "full_name": u.full_name, "username": u.username, "phone": u.phone or "", "email": u.email or ""}
            for u in qs.order_by("full_name")[:20]
        ])

    @action(detail=True, methods=["get"])
    def receipt(self, request, pk=None):
        p = self.get_object()
        if p.status != ManualPayment.STATUS_VERIFIED:
            raise ValidationError({"detail": "A receipt is issued once the payment is verified."})
        inst = p.institution
        req = p.enrollment_request
        return Response({
            "receipt_number": p.receipt_number,
            "issued_at": p.verified_at,
            "institution": {"name": inst.name, "code": inst.code, "address": inst.address or "",
                            "phone": inst.phone or "", "email": inst.email or ""},
            "student": {"id": p.student_id, "name": p.student.full_name, "username": p.student.username,
                        "phone": p.student.phone or "", "email": p.student.email or ""},
            "course": {
                "title": req.course_offering.course.title, "code": req.course_offering.course.code,
                "batch": f"{req.course_offering.academic_term.name}"
                         f"{' · ' + req.course_offering.section_code if req.course_offering.section_code else ''}",
            } if req else None,
            "list_price": services.money(req.list_price) if req else None,
            "discount": services.money(req.discount) if req else None,
            "coupon_code": req.coupon_code if req else "",
            "amount": services.money(p.amount),
            "method": p.method,
            "method_display": p.get_method_display(),
            "reference": p.reference,
            "paid_at": p.paid_at,
            "verified_by": p.verified_by.full_name if p.verified_by else "",
        })

    @action(detail=True, methods=["get"], url_path="proof", url_name="proof")
    def proof(self, request, pk=None):
        p = self.get_object()
        f = p.proof
        if f is None:
            raise NotFound("No proof attached.")
        if f.storage_key and f.status == FileUpload.STATUS_UPLOADED:
            from utils.r2_service import R2Service
            return HttpResponseRedirect(R2Service().generate_presigned_get(f.storage_key, filename=f.original_filename))
        if f.url:
            return HttpResponseRedirect(f.url)
        raise NotFound("File not available.")

    @action(detail=False, methods=["post"], url_path="proof-upload")
    def proof_upload(self, request):
        """Presigned upload for a payment screenshot. Confirm via /api/files/confirm-upload/<file_id>/."""
        from files.upload_registry import validate_mime
        from utils.r2_service import R2Service, build_key

        filename = str(request.data.get("filename") or "")[:200]
        content_type = str(request.data.get("content_type") or "")
        try:
            size = int(request.data.get("size_bytes") or 0)
        except (TypeError, ValueError):
            size = 0
        if not filename or size <= 0:
            raise ValidationError({"detail": "Choose a file."})
        if size > 5 * 1024 * 1024:
            raise ValidationError({"detail": "The file must be 5 MB or smaller."})
        if not validate_mime(content_type, ["image/", "application/pdf"]):
            raise ValidationError({"detail": "Upload an image or PDF."})
        key = build_key("payment_proofs", filename)
        upload = FileUpload.objects.create(
            owner=request.user, original_filename=filename, storage_key=key, mime_type=content_type,
            size_bytes=size, used_for="payment_proof", entity_type="payment_proof",
            entity_id=request.user.pk, status=FileUpload.STATUS_PENDING,
        )
        result = R2Service().generate_presigned_put(key=key, content_type=content_type, max_size=size)
        return Response({"file_id": upload.pk, "upload_url": result.upload_url, "storage_key": result.key,
                         "expires_in": result.expires_in}, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"])
    def summary(self, request):
        qs = self.get_queryset()
        by_status = {row["status"]: {"count": row["n"], "total": services.money(row["s"])}
                     for row in qs.values("status").annotate(n=Count("id"), s=Sum("amount"))}
        by_method = {row["method"]: services.money(row["s"])
                     for row in qs.filter(status="verified").values("method").annotate(s=Sum("amount"))}
        return Response({"by_status": by_status, "verified_by_method": by_method})

    @action(detail=False, methods=["get"])
    def export(self, request):
        qs = self.filter_queryset(self.get_queryset())[:5000]
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="payments-{timezone.localdate()}.csv"'
        response.write("﻿")  # Excel-friendly UTF-8 (Bengali names)
        writer = csv.writer(response)
        writer.writerow(["Receipt", "Date", "Student", "Username", "Course", "Method", "Reference", "Payer phone",
                         "Amount (BDT)", "Status", "Verified at", "Verified by"])
        for p in qs:
            req = p.enrollment_request
            writer.writerow([
                p.receipt_number, timezone.localtime(p.created_at).strftime("%Y-%m-%d %H:%M"),
                p.student.full_name, p.student.username, req.course_offering.course.title if req else "",
                p.get_method_display(), p.reference, p.payer_phone, services.money(p.amount), p.status,
                timezone.localtime(p.verified_at).strftime("%Y-%m-%d %H:%M") if p.verified_at else "",
                p.verified_by.full_name if p.verified_by else "",
            ])
        return response
