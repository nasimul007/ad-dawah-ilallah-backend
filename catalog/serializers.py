from decimal import Decimal

from rest_framework import serializers

from academics.models import Course, CourseOffering
from accounts.models import User
from accounts.scoping import is_platform_admin

from .models import (
    CourseListing, Coupon, EnrollmentRequest, ManualPayment, PaymentInstruction, PaymentMethod, seats_left,
)


# ---------------------------------------------------------------------------
# Shared pieces
# ---------------------------------------------------------------------------

def _offering_payload(offering):
    left = seats_left(offering)
    return {
        "id": offering.pk,
        "section_code": offering.section_code or "",
        "term": offering.academic_term.name if offering.academic_term_id else "",
        "mode": offering.mode,
        "status": offering.status,
        "start_date": offering.start_date,
        "end_date": offering.end_date,
        "max_students": offering.max_students,
        "seats_left": left,
        "is_full": left == 0,
    }


def _instructor_names(listing):
    names = []
    seen = set()
    for user in listing.course.instructors.all():
        if user.pk not in seen:
            seen.add(user.pk)
            names.append({"id": user.pk, "name": user.full_name or user.username, "photo": user.profile_photo or ""})
    for offering in listing.open_offerings().prefetch_related("instructors__user"):
        for ci in offering.instructors.all():
            if ci.user_id not in seen:
                seen.add(ci.user_id)
                names.append({"id": ci.user_id, "name": ci.user.full_name or ci.user.username, "photo": ci.user.profile_photo or ""})
    return names


class _ListingPresentationMixin(serializers.Serializer):
    title = serializers.SerializerMethodField()
    description = serializers.SerializerMethodField()
    thumbnail = serializers.SerializerMethodField()
    category = serializers.SerializerMethodField()
    level = serializers.SerializerMethodField()
    duration = serializers.SerializerMethodField()
    effective_price = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    course_code = serializers.CharField(source="course.code", read_only=True)

    def get_title(self, obj):
        return obj.course.title

    def get_description(self, obj):
        pc = obj.public_course
        return obj.summary or obj.course.description or (pc.description if pc else "") or ""

    def get_thumbnail(self, obj):
        pc = obj.public_course
        return obj.thumbnail_url or obj.course.thumbnail_url or (pc.thumbnail_url if pc else "") or ""

    def get_category(self, obj):
        pc = obj.public_course
        return obj.course.category or (pc.category if pc else "") or ""

    def get_level(self, obj):
        pc = obj.public_course
        return obj.course.level or (pc.level if pc else "") or ""

    def get_duration(self, obj):
        pc = obj.public_course
        if obj.duration_text:
            return obj.duration_text
        if pc and pc.duration:
            return pc.duration
        if obj.course.default_duration_weeks:
            return f"{obj.course.default_duration_weeks} weeks"
        return ""


# ---------------------------------------------------------------------------
# Public catalog
# ---------------------------------------------------------------------------

class PublicListingSerializer(_ListingPresentationMixin, serializers.ModelSerializer):
    next_start_date = serializers.SerializerMethodField()
    seats_left = serializers.SerializerMethodField()

    class Meta:
        model = CourseListing
        fields = [
            "id", "slug", "title", "headline", "description", "thumbnail", "category", "level", "duration",
            "language", "course", "course_code", "public_course", "price", "sale_price", "is_free", "effective_price",
            "enrollment_open", "requires_approval", "featured", "next_start_date", "seats_left",
        ]

    def _offerings(self, obj):
        cache = getattr(self, "_offering_cache", None)
        if cache is None:
            cache = self._offering_cache = {}
        if obj.pk not in cache:
            cache[obj.pk] = list(obj.open_offerings())
        return cache[obj.pk]

    def get_next_start_date(self, obj):
        dates = [o.start_date for o in self._offerings(obj) if o.start_date]
        return min(dates) if dates else None

    def get_seats_left(self, obj):
        total = 0
        for o in self._offerings(obj):
            left = seats_left(o)
            if left is None:
                return None
            total += left
        return total if self._offerings(obj) else 0


class PublicListingDetailSerializer(PublicListingSerializer):
    outline = serializers.SerializerMethodField()
    syllabus = serializers.SerializerMethodField()
    instructors = serializers.SerializerMethodField()
    batches = serializers.SerializerMethodField()

    class Meta(PublicListingSerializer.Meta):
        fields = PublicListingSerializer.Meta.fields + [
            "outcomes", "requirements", "faqs", "outline", "syllabus", "instructors", "batches",
        ]

    def get_outline(self, obj):
        from courses.models import Module

        modules = Module.objects.filter(course_id=obj.course_id).order_by("order", "id").prefetch_related("contents")
        return [
            {
                "id": m.pk,
                "title": m.title,
                "description": m.description or "",
                # Titles only - lesson bodies stay behind enrollment.
                "lessons": [c.title for c in sorted(m.contents.all(), key=lambda c: (c.order, c.pk))],
            }
            for m in modules
        ]

    def get_syllabus(self, obj):
        pc = obj.public_course
        return obj.course.syllabus or obj.course.outline or (pc.syllabus if pc else "") or ""

    def get_instructors(self, obj):
        return _instructor_names(obj)

    def get_batches(self, obj):
        return [_offering_payload(o) for o in self._offerings(obj)]


# ---------------------------------------------------------------------------
# Management
# ---------------------------------------------------------------------------

def _caller(serializer):
    request = serializer.context.get("request")
    return getattr(request, "user", None)


def _clean_str_list(value, field):
    if value in (None, ""):
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise serializers.ValidationError({field: "Must be a list of strings."})
    return [v.strip() for v in value if v.strip()][:30]


class ListingManageSerializer(_ListingPresentationMixin, serializers.ModelSerializer):
    course = serializers.PrimaryKeyRelatedField(queryset=Course.objects.all())
    offerings = serializers.PrimaryKeyRelatedField(queryset=CourseOffering.objects.all(), many=True, required=False)
    pending_requests = serializers.SerializerMethodField()

    class Meta:
        model = CourseListing
        fields = [
            "id", "institution", "course", "course_code", "public_course", "slug", "headline", "summary",
            "thumbnail_url", "duration_text", "language", "price", "sale_price", "is_free", "effective_price",
            "is_published", "enrollment_open", "requires_approval", "featured", "order", "offerings",
            "outcomes", "requirements", "faqs", "title", "description", "thumbnail", "category", "level",
            "duration", "pending_requests", "created_at", "updated_at",
        ]
        read_only_fields = ("institution", "created_at", "updated_at")

    def get_pending_requests(self, obj):
        return obj.enrollment_requests.filter(status="pending").count()

    def validate_slug(self, value):
        if value.isdigit():
            raise serializers.ValidationError("Slug cannot be only digits.")
        return value.lower()

    def validate_outcomes(self, value):
        return _clean_str_list(value, "outcomes")

    def validate_requirements(self, value):
        return _clean_str_list(value, "requirements")

    def validate_faqs(self, value):
        if value in (None, ""):
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("Must be a list.")
        out = []
        for item in value[:30]:
            if not isinstance(item, dict) or not str(item.get("q", "")).strip():
                raise serializers.ValidationError("Each FAQ needs a question.")
            out.append({"q": str(item["q"]).strip(), "a": str(item.get("a", "")).strip()})
        return out

    def validate(self, attrs):
        user = _caller(self)
        course = attrs.get("course") or getattr(self.instance, "course", None)
        if course is not None and user is not None and not is_platform_admin(user):
            if course.institution_id != user.institution_id:
                raise serializers.ValidationError({"course": "This course belongs to another institution."})
        for offering in attrs.get("offerings", []) or []:
            if course is not None and offering.course_id != course.pk:
                raise serializers.ValidationError({"offerings": "Batches must belong to the selected course."})
        price = attrs.get("price", getattr(self.instance, "price", 0))
        sale = attrs.get("sale_price", getattr(self.instance, "sale_price", None))
        if price is not None and price < 0:
            raise serializers.ValidationError({"price": "Price cannot be negative."})
        if sale is not None and (sale < 0 or (price is not None and sale > price)):
            raise serializers.ValidationError({"sale_price": "Sale price must be between 0 and the price."})
        return attrs


class PaymentInstructionSerializer(serializers.ModelSerializer):
    method_display = serializers.CharField(source="get_method_display", read_only=True)

    class Meta:
        model = PaymentInstruction
        fields = [
            "id", "institution", "method", "method_display", "label", "account_name", "account_number",
            "account_type", "bank_name", "branch_name", "routing_number", "instructions", "is_active", "order",
        ]
        read_only_fields = ("institution",)


class CouponSerializer(serializers.ModelSerializer):
    used_count = serializers.IntegerField(read_only=True)
    listing_slug = serializers.CharField(source="listing.slug", read_only=True, default="")

    class Meta:
        model = Coupon
        fields = [
            "id", "institution", "code", "description", "discount_type", "value", "listing", "listing_slug",
            "valid_from", "valid_until", "max_uses", "used_count", "is_active", "created_at",
        ]
        read_only_fields = ("institution", "created_at")

    def validate_code(self, value):
        value = value.strip().upper()
        if not value or " " in value:
            raise serializers.ValidationError("Use letters and numbers without spaces.")
        return value

    def validate(self, attrs):
        dtype = attrs.get("discount_type", getattr(self.instance, "discount_type", Coupon.TYPE_PERCENT))
        value = attrs.get("value", getattr(self.instance, "value", None))
        if value is not None:
            if value <= 0:
                raise serializers.ValidationError({"value": "Must be greater than zero."})
            if dtype == Coupon.TYPE_PERCENT and value > 100:
                raise serializers.ValidationError({"value": "A percentage cannot exceed 100."})
        start = attrs.get("valid_from", getattr(self.instance, "valid_from", None))
        end = attrs.get("valid_until", getattr(self.instance, "valid_until", None))
        if start and end and end <= start:
            raise serializers.ValidationError({"valid_until": "Must be after the start."})
        user = _caller(self)
        listing = attrs.get("listing")
        if listing is not None and user is not None and not is_platform_admin(user):
            if listing.institution_id != user.institution_id:
                raise serializers.ValidationError({"listing": "This listing belongs to another institution."})
        return attrs


# ---------------------------------------------------------------------------
# Enrollment requests & payments
# ---------------------------------------------------------------------------

class _StudentMini(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "username", "full_name", "email", "phone"]


class ManualPaymentSerializer(serializers.ModelSerializer):
    method_display = serializers.CharField(source="get_method_display", read_only=True)
    student_detail = _StudentMini(source="student", read_only=True)
    course_title = serializers.SerializerMethodField()
    recorded_by_name = serializers.CharField(source="recorded_by.full_name", read_only=True, default="")
    verified_by_name = serializers.CharField(source="verified_by.full_name", read_only=True, default="")
    proof_url = serializers.SerializerMethodField()

    class Meta:
        model = ManualPayment
        fields = [
            "id", "institution", "enrollment_request", "student", "student_detail", "course_title", "method",
            "method_display", "amount", "reference", "payer_phone", "paid_at", "proof", "proof_url", "note",
            "status", "verified_at", "verified_by", "verified_by_name", "rejection_reason", "receipt_number",
            "recorded_by", "recorded_by_name", "created_at",
        ]
        read_only_fields = fields

    def get_course_title(self, obj):
        req = obj.enrollment_request
        return req.course_offering.course.title if req else ""

    def get_proof_url(self, obj):
        if not obj.proof_id:
            return ""
        from django.urls import reverse
        request = self.context.get("request")
        path = reverse("catalog-payment-proof", kwargs={"pk": obj.pk})
        return request.build_absolute_uri(path) if request else path


class PaymentSubmitSerializer(serializers.Serializer):
    method = serializers.ChoiceField(choices=PaymentMethod.choices)
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.01"))
    reference = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    payer_phone = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    paid_at = serializers.DateTimeField(required=False, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True, default="")
    proof = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, attrs):
        if attrs["method"] != "cash" and not attrs.get("reference", "").strip():
            raise serializers.ValidationError({"reference": "Enter the transaction ID."})
        attrs["reference"] = attrs.get("reference", "").strip()
        return attrs


class RecordPaymentSerializer(PaymentSubmitSerializer):
    student = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), required=False)
    enrollment_request = serializers.PrimaryKeyRelatedField(queryset=EnrollmentRequest.objects.all(), required=False)

    def validate(self, attrs):
        attrs = super(PaymentSubmitSerializer, self).validate(attrs)  # cash needs no reference
        attrs["reference"] = attrs.get("reference", "").strip()
        if not attrs.get("student") and not attrs.get("enrollment_request"):
            raise serializers.ValidationError({"student": "Choose a student or an enrollment request."})
        return attrs


class EnrollmentRequestSerializer(serializers.ModelSerializer):
    student_detail = _StudentMini(source="student", read_only=True)
    course_title = serializers.CharField(source="course_offering.course.title", read_only=True)
    course_code = serializers.CharField(source="course_offering.course.code", read_only=True)
    listing_slug = serializers.CharField(source="listing.slug", read_only=True, default="")
    listing_thumbnail = serializers.SerializerMethodField()
    offering = serializers.SerializerMethodField()
    payments = ManualPaymentSerializer(many=True, read_only=True)
    amount_paid = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    payment_status = serializers.CharField(read_only=True)
    requires_approval = serializers.SerializerMethodField()
    reviewed_by_name = serializers.CharField(source="reviewed_by.full_name", read_only=True, default="")

    class Meta:
        model = EnrollmentRequest
        fields = [
            "id", "institution", "student", "student_detail", "listing", "listing_slug", "listing_thumbnail",
            "course_offering", "course_title", "course_code", "offering", "status", "list_price", "discount",
            "amount_due", "amount_paid", "payment_status", "coupon_code", "note", "decision_reason",
            "reviewed_by", "reviewed_by_name", "reviewed_at", "enrollment", "requires_approval", "payments",
            "created_at", "updated_at",
        ]
        read_only_fields = fields

    def get_offering(self, obj):
        return _offering_payload(obj.course_offering)

    def get_listing_thumbnail(self, obj):
        listing = obj.listing
        if listing is None:
            return obj.course_offering.course.thumbnail_url or ""
        return listing.thumbnail_url or listing.course.thumbnail_url or ""

    def get_requires_approval(self, obj):
        return bool(obj.listing.requires_approval) if obj.listing else True


class ApplySerializer(serializers.Serializer):
    listing = serializers.SlugRelatedField(slug_field="slug", queryset=CourseListing.objects.all())
    course_offering = serializers.PrimaryKeyRelatedField(queryset=CourseOffering.objects.all())
    coupon_code = serializers.CharField(required=False, allow_blank=True, default="")
    note = serializers.CharField(required=False, allow_blank=True, default="", max_length=1000)


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default="", max_length=1000)

