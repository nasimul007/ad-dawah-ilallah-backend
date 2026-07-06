from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import PublicCourseViewSet

router = DefaultRouter()
router.register(r'', PublicCourseViewSet, basename='public-course')

urlpatterns = [
    path('', include(router.urls)),
]
