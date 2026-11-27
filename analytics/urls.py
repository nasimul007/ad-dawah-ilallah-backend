from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()

urlpatterns = [
    path("teaching/overview/", views.TeachingOverviewView.as_view(), name="analytics-teaching-overview"),
    path(
        "teaching/offerings/<int:offering_id>/roster/",
        views.TeachingRosterView.as_view(),
        name="analytics-teaching-roster",
    ),
    path("grading-queue/", views.GradingQueueView.as_view(), name="analytics-grading-queue"),
    path("overview/", views.OverviewView.as_view(), name="analytics-overview"),
    path("audit-logs/", views.AuditLogListView.as_view(), name="analytics-audit-logs"),
    path("audit-logs/facets/", views.AuditLogFacetsView.as_view(), name="analytics-audit-log-facets"),
    path("audit-logs/export/", views.AuditLogExportView.as_view(), name="analytics-audit-log-export"),
    path("", include(router.urls)),
]
