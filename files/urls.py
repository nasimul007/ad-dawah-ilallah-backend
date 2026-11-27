from django.urls import path

from files.views import (
    InitiateUploadView,
    ConfirmUploadView,
    InitiateImageUploadView,
    ConfirmImageUploadView,
    FileDownloadView,
)

urlpatterns = [
    path("initiate-upload/", InitiateUploadView.as_view(), name="files-initiate-upload"),
    path("confirm-upload/<int:pk>/", ConfirmUploadView.as_view(), name="files-confirm-upload"),
    path("initiate-image-upload/", InitiateImageUploadView.as_view(), name="files-initiate-image-upload"),
    path("confirm-image-upload/", ConfirmImageUploadView.as_view(), name="files-confirm-image-upload"),
    path("<int:pk>/download/", FileDownloadView.as_view(), name="files-download"),
]
