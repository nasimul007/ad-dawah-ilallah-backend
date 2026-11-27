from django.urls import reverse


def file_download_url(request, file_id) -> str:
    """Absolute URL of the access-checked download endpoint for a FileUpload."""
    path = reverse("files-download", kwargs={"pk": file_id})
    return request.build_absolute_uri(path) if request is not None else path
