from django.http import HttpResponseRedirect
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from files.models import FileUpload
from files.serializers import (
    InitiateUploadSerializer,
    ConfirmUploadResponseSerializer,
    InitiateImageUploadSerializer,
    ConfirmImageUploadSerializer,
)
from files.access import can_attach_to_entity, can_download
from files.upload_registry import ATTACHMENT_PURPOSES, IMAGE_PURPOSES, validate_mime
from utils.r2_service import R2Service, build_key


class InitiateUploadView(APIView):
    """Initiate an FK-backed attachment upload (assignment submissions/instructions)."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = InitiateUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        purpose = ATTACHMENT_PURPOSES[data["used_for"]]
        if not can_attach_to_entity(request.user, data["used_for"], data["entity_id"]):
            return Response(
                {"detail": "You cannot upload files for this item."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if not validate_mime(data["content_type"], purpose.allowed_mime_prefixes):
            return Response(
                {"detail": "File type not allowed for this upload."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        key = build_key(purpose.prefix, data["filename"])

        file_upload = FileUpload.objects.create(
            owner=request.user,
            original_filename=data["filename"],
            storage_key=key,
            mime_type=data["content_type"],
            size_bytes=data["size_bytes"],
            used_for=data["used_for"],
            entity_type=data["used_for"],
            entity_id=data["entity_id"],
            status=FileUpload.STATUS_PENDING,
        )

        r2 = R2Service()
        result = r2.generate_presigned_put(
            key=key,
            content_type=data["content_type"],
            max_size=data["size_bytes"],
        )

        return Response(
            {
                "file_id": file_upload.id,
                "upload_url": result.upload_url,
                "storage_key": result.key,
                "expires_in": result.expires_in,
            },
            status=status.HTTP_201_CREATED,
        )


class ConfirmUploadView(APIView):
    """Confirm an FK-backed attachment upload is complete."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            file_upload = FileUpload.objects.get(pk=pk, owner=request.user)
        except FileUpload.DoesNotExist:
            return Response(
                {"detail": "File not found."}, status=status.HTTP_404_NOT_FOUND
            )

        r2 = R2Service()
        if not r2.check_object_exists(file_upload.storage_key):
            return Response(
                {"detail": "Upload not found in storage. Please complete the upload first."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Attachments are private: no public URL is stored; reads go through
        # FileDownloadView, which issues short-lived signed URLs.
        file_upload.status = FileUpload.STATUS_UPLOADED
        file_upload.save(update_fields=["status"])

        return Response(
            ConfirmUploadResponseSerializer(file_upload, context={"request": request}).data
        )


class FileDownloadView(APIView):
    """
    GET /api/files/<id>/download/

    Access-checked download of a private attachment: redirects to a
    short-lived presigned R2 URL. Legacy rows stored with a local `file`
    or an old public `file_url` are redirected to that URL instead.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        file_upload = FileUpload.objects.filter(pk=pk).first()
        if file_upload is None or not can_download(request.user, file_upload):
            # 404 for both, so file ids can't be probed.
            return Response({"detail": "File not found."}, status=status.HTTP_404_NOT_FOUND)

        if file_upload.storage_key and file_upload.status == FileUpload.STATUS_UPLOADED:
            url = R2Service().generate_presigned_get(
                file_upload.storage_key, filename=file_upload.original_filename
            )
            return HttpResponseRedirect(url)

        legacy = file_upload.url
        if legacy:
            return HttpResponseRedirect(legacy)
        return Response({"detail": "File not available."}, status=status.HTTP_404_NOT_FOUND)


class InitiateImageUploadView(APIView):
    """
    Initiate a stateless image upload (activity/news/branch covers, course
    thumbnails). No `FileUpload` row is created - the caller stores the
    resulting public URL directly on its own model field.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = InitiateImageUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        purpose = IMAGE_PURPOSES[data["purpose"]]
        if not purpose.check_permission(request.user):
            return Response(
                {"detail": "You do not have permission to upload this image."},
                status=status.HTTP_403_FORBIDDEN,
            )

        if not validate_mime(data["content_type"], purpose.allowed_mime_prefixes):
            return Response(
                {"detail": "Only image uploads are allowed for this purpose."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        key = build_key(purpose.prefix, data["filename"])
        r2 = R2Service()
        result = r2.generate_presigned_put(
            key=key,
            content_type=data["content_type"],
            max_size=data["size_bytes"],
        )

        return Response(
            {
                "upload_url": result.upload_url,
                "storage_key": result.key,
                "expires_in": result.expires_in,
            },
            status=status.HTTP_201_CREATED,
        )


class ConfirmImageUploadView(APIView):
    """Confirm a stateless image upload and return its permanent public URL."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = ConfirmImageUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        purpose = IMAGE_PURPOSES[data["purpose"]]
        if not purpose.check_permission(request.user):
            return Response(
                {"detail": "You do not have permission to upload this image."},
                status=status.HTTP_403_FORBIDDEN,
            )

        key = data["key"]
        if not key.startswith(f"{purpose.prefix}/"):
            return Response(
                {"detail": "Storage key does not match the given purpose."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        r2 = R2Service()
        if not r2.check_object_exists(key):
            return Response(
                {"detail": "Upload not found in storage. Please complete the upload first."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response({"url": r2.public_url(key)})
