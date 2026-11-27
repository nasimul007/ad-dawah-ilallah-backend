from django.contrib import admin

from .models import CourseListing, Coupon, EnrollmentRequest, ManualPayment, PaymentInstruction, ReceiptCounter


@admin.register(CourseListing)
class CourseListingAdmin(admin.ModelAdmin):
    list_display = ("slug", "course", "institution", "price", "sale_price", "is_free", "is_published", "enrollment_open")
    list_filter = ("institution", "is_published", "is_free", "enrollment_open", "featured")
    search_fields = ("slug", "course__title", "course__code")
    filter_horizontal = ("offerings",)


@admin.register(PaymentInstruction)
class PaymentInstructionAdmin(admin.ModelAdmin):
    list_display = ("institution", "method", "account_number", "account_name", "is_active", "order")
    list_filter = ("institution", "method", "is_active")


@admin.register(Coupon)
class CouponAdmin(admin.ModelAdmin):
    list_display = ("code", "institution", "discount_type", "value", "listing", "valid_until", "max_uses", "is_active")
    list_filter = ("institution", "discount_type", "is_active")
    search_fields = ("code",)


class ManualPaymentInline(admin.TabularInline):
    model = ManualPayment
    extra = 0
    fields = ("method", "amount", "reference", "status", "receipt_number", "verified_at")
    readonly_fields = fields
    can_delete = False


@admin.register(EnrollmentRequest)
class EnrollmentRequestAdmin(admin.ModelAdmin):
    list_display = ("id", "student", "course_offering", "status", "amount_due", "created_at")
    list_filter = ("institution", "status")
    search_fields = ("student__full_name", "student__username")
    raw_id_fields = ("student", "course_offering", "listing", "coupon", "enrollment", "reviewed_by")
    inlines = [ManualPaymentInline]


@admin.register(ManualPayment)
class ManualPaymentAdmin(admin.ModelAdmin):
    list_display = ("receipt_number", "student", "method", "amount", "reference", "status", "created_at")
    list_filter = ("institution", "method", "status")
    search_fields = ("reference", "receipt_number", "student__full_name")
    raw_id_fields = ("student", "enrollment_request", "proof", "verified_by", "recorded_by")


admin.site.register(ReceiptCounter)
