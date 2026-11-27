from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    BookmarkViewSet, CertificateViewSet, ContinueLearningView, CourseLearningView,
    LearningStatsView, LessonNoteViewSet, LessonProgressViewSet, VerifyCertificateView,
)

router = DefaultRouter()
router.register("progress", LessonProgressViewSet, basename="learning-progress")
router.register("notes", LessonNoteViewSet, basename="learning-notes")
router.register("bookmarks", BookmarkViewSet, basename="learning-bookmarks")
router.register("certificates", CertificateViewSet, basename="learning-certificates")

urlpatterns = [
    path("courses/<int:course_id>/", CourseLearningView.as_view(), name="learning-course"),
    path("continue/", ContinueLearningView.as_view(), name="learning-continue"),
    path("stats/", LearningStatsView.as_view(), name="learning-stats"),
    path("verify/<str:code>/", VerifyCertificateView.as_view(), name="learning-verify"),
    path("", include(router.urls)),
]
