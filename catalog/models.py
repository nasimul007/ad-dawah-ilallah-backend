"""
Public course catalog, self-enrollment requests and *manual* payments.

There is no online payment gateway: students pay by bKash / Nagad / Rocket /
bank transfer / cash and submit the transaction reference; staff with
`ENROLLMENT_REVIEW` verify the payment and approve the request, which creates
the `academics.CourseEnrollment(enrollment_source="self")`.
"""
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from institutions.models import Institution


ZERO = Decimal("0.00")


def _not_numeric(value):
    if value and value.isdigit():
        raise ValidationError("Slug cannot be only digits.")


class CourseListing(models.Model):
    """Puts an `academics.Course` on the public catalog with a price."""

    institution = models.ForeignKey(Institution, on_delete=models.CASCADE, related_name="catalog_listings")
    course = models.OneToOneField("academics.Course", on_delete=models.CASCADE, related_name="catalog_listing")
    public_course = models.ForeignKey(
        "public_courses.PublicCourse", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="catalog_listings",
        help_text="Optional legacy landing-page entry this listing supersedes.",
    )

    slug = models.SlugField(max_length=120, unique=True, validators=[_not_numeric])
    headline = models.CharField(max_length=255, blank=True, default="")
    summary = models.TextField(blank=True, default="", help_text="Overrides the course description on the catalog.")
    thumbnail_url = models.CharField(max_length=1000, blank=True, default="")
    duration_text = models.CharField(max_length=100, blank=True, default="")
    language = models.CharField(max_length=50, blank=True, default="")

    price = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO, help_text="BDT")
    sale_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    is_free = models.BooleanField(default=False)

    is_published = models.BooleanField(default=False)
    enrollment_open = models.BooleanField(default=True)
    requires_approval = models.BooleanField(default=True)
    featured = models.BooleanField(default=False)
    order = models.IntegerField(default=0)

    offerings = models.ManyToManyField(
        "academics.CourseOffering", blank=True, related_name="catalog_listings",
        help_text="Batches that accept enrollment. Empty = running/upcoming batches of the course.",
    )

    outcomes = models.JSONField(default=list, blank=True)
    requirements = models.JSONField(default=list, blank=True)
    faqs = models.JSONField(default=list, blank=True, help_text='[{"q": "...", "a": "..."}]')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        db_table = "catalog_listings"
        ordering = ["-featured", "order", "id"]

    def __str__(self):
        return self.slug

    @property
    def effective_price(self) -> Decimal:
        if self.is_free:
            return ZERO
        if self.sale_price is not None and self.sale_price < self.price:
            return self.sale_price
        return self.price

    def open_offerings(self):
        """Batches that currently accept enrollment (full ones included; callers check seats)."""
        from academics.models import CourseOffering

        today = timezone.localdate()
        explicit = list(self.offerings.all()) if self.pk else []
        if explicit:
            qs = CourseOffering.objects.filter(pk__in=[o.pk for o in explicit]).exclude(
                status__in=("completed", "cancelled")
            )
        else:
            qs = CourseOffering.objects.filter(course_id=self.course_id).filter(
                models.Q(status="running") | models.Q(status="draft", start_date__gte=today)
            )
        qs = qs.filter(models.Q(end_date__isnull=True) | models.Q(end_date__gte=today))
        return qs.select_related("academic_term").order_by("start_date", "id")


SEAT_STATUSES = ("pending", "active")


def seats_left(offering):
    if not offering.max_students:
        return None
    taken = offering.enrollments.filter(status__in=SEAT_STATUSES).count()
    return max(offering.max_students - taken, 0)


class PaymentMethod(models.TextChoices):
    BKASH = "bkash", "bKash"
    NAGAD = "nagad", "Nagad"
    ROCKET = "rocket", "Rocket"
    BANK = "bank", "Bank transfer"
    CASH = "cash", "Cash"
    OTHER = "other", "Other"


class PaymentInstruction(models.Model):
    """How to pay an institution: one row per account (bKash number, bank account ...)."""

    institution = models.ForeignKey(Institution, on_delete=models.CASCADE, related_name="payment_instructions")
    method = models.CharField(max_length=20, choices=PaymentMethod.choices)
    label = models.CharField(max_length=100, blank=True, default="")
    account_name = models.CharField(max_length=150, blank=True, default="")
    account_number = models.CharField(max_length=100, blank=True, default="")
    account_type = models.CharField(max_length=50, blank=True, default="", help_text="personal / merchant / agent")
    bank_name = models.CharField(max_length=150, blank=True, default="")
    branch_name = models.CharField(max_length=150, blank=True, default="")
    routing_number = models.CharField(max_length=50, blank=True, default="")
    instructions = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)
    order = models.IntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "catalog_payment_instructions"
        ordering = ["order", "id"]

    def __str__(self):
        return f"{self.get_method_display()} {self.account_number}"


class Coupon(models.Model):
    TYPE_PERCENT = "percent"
    TYPE_FIXED = "fixed"
    TYPE_CHOICES = ((TYPE_PERCENT, "Percent"), (TYPE_FIXED, "Fixed amount"))

    institution = models.ForeignKey(Institution, on_delete=models.CASCADE, related_name="coupons")
    code = models.CharField(max_length=40)
    description = models.CharField(max_length=255, blank=True, default="")
    discount_type = models.CharField(max_length=10, choices=TYPE_CHOICES, default=TYPE_PERCENT)
    value = models.DecimalField(max_digits=10, decimal_places=2)
    listing = models.ForeignKey(
        CourseListing, null=True, blank=True, on_delete=models.CASCADE, related_name="coupons",
        help_text="Limit to one listing; empty = every listing of the institution.",
    )
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)
    max_uses = models.PositiveIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        db_table = "catalog_coupons"
        ordering = ["-created_at"]
        unique_together = ("institution", "code")

    def __str__(self):
        return self.code

    @property
    def used_count(self) -> int:
        return self.enrollment_requests.exclude(status__in=("rejected", "cancelled")).count()

    def discount_for(self, amount: Decimal) -> Decimal:
        amount = Decimal(amount or 0)
        if self.discount_type == self.TYPE_PERCENT:
            pct = min(max(Decimal(self.value), ZERO), Decimal("100"))
            discount = (amount * pct / Decimal("100")).quantize(Decimal("0.01"))
        else:
            discount = Decimal(self.value).quantize(Decimal("0.01"))
        return min(max(discount, ZERO), amount)

    def check_usable(self, listing, at=None):
        """Return an error message, or None if the coupon applies to `listing`."""
        at = at or timezone.now()
        if not self.is_active:
            return "This coupon is not active."
        if self.institution_id != listing.institution_id:
            return "This coupon is not valid for this course."
        if self.listing_id and self.listing_id != listing.pk:
            return "This coupon is not valid for this course."
        if self.valid_from and at < self.valid_from:
            return "This coupon is not valid yet."
        if self.valid_until and at > self.valid_until:
            return "This coupon has expired."
        if self.max_uses is not None and self.used_count >= self.max_uses:
            return "This coupon has reached its usage limit."
        return None


class EnrollmentRequest(models.Model):
    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = (
        (STATUS_PENDING, "Pending"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_CANCELLED, "Cancelled"),
    )
    OPEN_STATUSES = (STATUS_PENDING, STATUS_APPROVED)

    institution = models.ForeignKey(Institution, on_delete=models.CASCADE, related_name="enrollment_requests")
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="catalog_enrollment_requests")
    listing = models.ForeignKey(CourseListing, null=True, blank=True, on_delete=models.SET_NULL, related_name="enrollment_requests")
    course_offering = models.ForeignKey("academics.CourseOffering", on_delete=models.CASCADE, related_name="enrollment_requests")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)

    list_price = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    discount = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    amount_due = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    coupon = models.ForeignKey(Coupon, null=True, blank=True, on_delete=models.SET_NULL, related_name="enrollment_requests")
    coupon_code = models.CharField(max_length=40, blank=True, default="")

    note = models.TextField(blank=True, default="")
    decision_reason = models.TextField(blank=True, default="")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    enrollment = models.ForeignKey(
        "academics.CourseEnrollment", null=True, blank=True, on_delete=models.SET_NULL, related_name="catalog_requests"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "catalog_enrollment_requests"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["institution", "status"]), models.Index(fields=["student", "status"])]

    def __str__(self):
        return f"{self.student_id} → {self.course_offering_id} ({self.status})"

    @property
    def amount_paid(self) -> Decimal:
        total = self.payments.filter(status=ManualPayment.STATUS_VERIFIED).aggregate(s=models.Sum("amount"))["s"]
        return total or ZERO

    @property
    def is_paid(self) -> bool:
        return self.amount_due <= ZERO or self.amount_paid >= self.amount_due

    @property
    def payment_status(self) -> str:
        """not_required | awaiting | submitted | verified | rejected"""
        if self.amount_due <= ZERO:
            return "not_required"
        if self.is_paid:
            return "verified"
        statuses = [p.status for p in self.payments.all()]
        if ManualPayment.STATUS_PENDING in statuses:
            return "submitted"
        if statuses and statuses[0] == ManualPayment.STATUS_REJECTED:
            return "rejected"
        if ManualPayment.STATUS_VERIFIED in statuses:
            return "awaiting"  # partially paid
        return "awaiting"


class ManualPayment(models.Model):
    STATUS_PENDING = "pending"
    STATUS_VERIFIED = "verified"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = (
        (STATUS_PENDING, "Pending"),
        (STATUS_VERIFIED, "Verified"),
        (STATUS_REJECTED, "Rejected"),
    )

    institution = models.ForeignKey(Institution, on_delete=models.CASCADE, related_name="manual_payments")
    enrollment_request = models.ForeignKey(
        EnrollmentRequest, null=True, blank=True, on_delete=models.SET_NULL, related_name="payments"
    )
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="manual_payments")

    method = models.CharField(max_length=20, choices=PaymentMethod.choices)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    reference = models.CharField(max_length=100, blank=True, default="", help_text="Transaction / receipt id")
    payer_phone = models.CharField(max_length=30, blank=True, default="")
    paid_at = models.DateTimeField(null=True, blank=True)
    proof = models.ForeignKey("files.FileUpload", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    note = models.TextField(blank=True, default="")

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    rejection_reason = models.TextField(blank=True, default="")
    receipt_number = models.CharField(max_length=40, blank=True, default="")

    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "catalog_manual_payments"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["institution", "status"])]

    def __str__(self):
        return f"{self.get_method_display()} {self.amount} ({self.status})"


class ReceiptCounter(models.Model):
    """Sequential receipt numbers per institution (row-locked when issuing)."""

    institution = models.OneToOneField(Institution, on_delete=models.CASCADE, related_name="receipt_counter")
    last_number = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "catalog_receipt_counters"
