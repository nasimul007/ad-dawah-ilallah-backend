from django.urls import path, include
from rest_framework.routers import DefaultRouter
from institutions.views import InstitutionViewSet, DepartmentViewSet

router = DefaultRouter()
router.register("institutions", InstitutionViewSet, basename="institutions")
router.register("departments", DepartmentViewSet, basename="departments")

urlpatterns = [
    path("", include(router.urls)),
]