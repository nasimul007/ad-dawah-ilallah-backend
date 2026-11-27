from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    CouponViewSet, EnrollmentRequestViewSet, ListingManageViewSet, ManualPaymentViewSet,
    PaymentInstructionViewSet, PublicListingViewSet,
)

router = DefaultRouter()
router.register(r"listings", PublicListingViewSet, basename="catalog-listing")
router.register(r"manage/listings", ListingManageViewSet, basename="catalog-manage-listing")
router.register(r"payment-instructions", PaymentInstructionViewSet, basename="catalog-payment-instruction")
router.register(r"coupons", CouponViewSet, basename="catalog-coupon")
router.register(r"requests", EnrollmentRequestViewSet, basename="catalog-request")
router.register(r"payments", ManualPaymentViewSet, basename="catalog-payment")

urlpatterns = [
    path("", include(router.urls)),
]
