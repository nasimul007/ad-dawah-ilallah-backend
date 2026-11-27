from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("notifications", views.NotificationViewSet, basename="notification")
router.register("announcements", views.AnnouncementViewSet, basename="announcement")
router.register("questions", views.LessonQuestionViewSet, basename="lesson-question")
router.register("answers", views.LessonAnswerViewSet, basename="lesson-answer")
router.register("reviews", views.CourseReviewViewSet, basename="course-review")

urlpatterns = [
    path("preferences/", views.NotificationPreferenceView.as_view(), name="notification-preferences"),
    path("", include(router.urls)),
]
