from django.urls import path

from . import views

urlpatterns = [
    path("me/", views.MyResultsView.as_view(), name="gradebook-me"),
    path("offerings/", views.GradebookOfferingsView.as_view(), name="gradebook-offerings"),
    path("offerings/<int:pk>/", views.OfferingGradebookView.as_view(), name="gradebook-offering"),
    path("offerings/<int:pk>/export.csv", views.OfferingGradebookCSVView.as_view(), name="gradebook-offering-csv"),
    path("offerings/<int:pk>/calculate-results/", views.CalculateCourseResultsView.as_view(),
         name="gradebook-calculate-results"),
    path("offerings/<int:pk>/publish-results/", views.PublishCourseResultsView.as_view(),
         name="gradebook-publish-results"),
    path("assignments/<int:pk>/grading/", views.AssignmentGradingView.as_view(), name="gradebook-assignment-grading"),
    path("submissions/grade/", views.BulkGradeView.as_view(), name="gradebook-bulk-grade"),
    path("submissions/<int:pk>/return/", views.ReturnForRevisionView.as_view(), name="gradebook-return"),
    path("submissions/<int:pk>/resubmit/", views.ResubmitView.as_view(), name="gradebook-resubmit"),
    path("leaderboard/", views.LeaderboardView.as_view(), name="gradebook-leaderboard"),
    path("leaderboard/preference/", views.LeaderboardPreferenceView.as_view(), name="gradebook-leaderboard-pref"),
]
