from django.urls import path, include
from rest_framework.routers import DefaultRouter
from courses.views import ModuleViewSet, CourseContentViewSet

router = DefaultRouter()
router.register("modules", ModuleViewSet, basename="modules")
router.register("contents", CourseContentViewSet, basename="contents")

urlpatterns = [
    path("", include(router.urls)),
]

