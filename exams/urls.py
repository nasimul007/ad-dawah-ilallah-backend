from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("exams", views.ExamViewSet, basename="exam")
router.register("sections", views.ExamSectionViewSet, basename="exam-section")
router.register("questions", views.QuestionViewSet, basename="exam-question")
router.register("banks", views.QuestionBankViewSet, basename="question-bank")
router.register("attempts", views.AttemptGradingViewSet, basename="exam-attempt")
router.register("my-exams", views.StudentExamViewSet, basename="my-exam")
router.register("my-attempts", views.StudentAttemptViewSet, basename="my-attempt")

urlpatterns = [
    path("", include(router.urls)),
]
