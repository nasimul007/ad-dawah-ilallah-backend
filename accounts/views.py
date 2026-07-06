from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response

from accounts.filters import UserFilter, PermissionFilter, RoleFilter
from accounts.models import User, Role, Permission
from accounts.permissions import HasPermissionCode
from accounts.serializers import (
    UserSerializer,
    RoleSerializer,
    PermissionSerializer,
    InitiateProfilePhotoUploadSerializer,
    ConfirmProfilePhotoUploadSerializer,
    ChangePasswordSerializer,
)
from utils.r2_service import R2Service, build_key
from utils.turnstile import verify_turnstile

PROFILE_PHOTO_PREFIX = "profile_photos"


class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all().order_by("-id")
    serializer_class = UserSerializer
    filter_backends = [OrderingFilter]
    filterset_class = UserFilter
    ordering_fields = ["id", "username", "full_name", "created_at"]

    required_permission = "USER_MANAGEMENT"
    permission_classes = [IsAuthenticated, HasPermissionCode]

    def get_permissions(self):
        """
        Allow public access (AllowAny) for user creation (POST),
        but require authentication and permission for other actions.
        """
        if self.action == 'create':
            return [AllowAny()]
        return super().get_permissions()

    def create(self, request, *args, **kwargs):
        # Verify Cloudflare Turnstile token for public registration
        turnstile_token = request.data.get('cf_turnstile_response', '')
        remote_ip = request.META.get('HTTP_X_FORWARDED_FOR', request.META.get('REMOTE_ADDR', ''))
        if not verify_turnstile(turnstile_token, remote_ip):
            return Response(
                {"detail": "Security verification failed. Please complete the challenge."},
                status=status.HTTP_400_BAD_REQUEST
            )
        return super().create(request, *args, **kwargs)

    # Endpoint to get the current authenticated user
    @action(detail=False, methods=["get"], permission_classes=[IsAuthenticated])
    def me(self, request):
        serializer = self.get_serializer(request.user)
        return Response(serializer.data)

    # Step 1: get a presigned R2 upload URL for the current user's profile photo.
    @action(
        detail=False,
        methods=["post"],
        url_path="initiate-profile-photo-upload",
        permission_classes=[IsAuthenticated],
    )
    def initiate_profile_photo_upload(self, request):
        serializer = InitiateProfilePhotoUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        key = build_key(f"{PROFILE_PHOTO_PREFIX}/{request.user.id}", data["filename"])
        result = R2Service().generate_presigned_put(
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

    # Step 2: confirm the R2 upload finished and save the public URL.
    @action(
        detail=False,
        methods=["post"],
        url_path="confirm-profile-photo-upload",
        permission_classes=[IsAuthenticated],
    )
    def confirm_profile_photo_upload(self, request):
        serializer = ConfirmProfilePhotoUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        key = serializer.validated_data["key"]

        if not key.startswith(f"{PROFILE_PHOTO_PREFIX}/{request.user.id}/"):
            return Response(
                {"detail": "Storage key does not belong to this user."},
                status=status.HTTP_403_FORBIDDEN,
            )

        r2 = R2Service()
        if not r2.check_object_exists(key):
            return Response(
                {"detail": "Upload not found in storage. Please complete the upload first."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        request.user.profile_photo = r2.public_url(key)
        request.user.save(update_fields=["profile_photo"])

        return Response(
            {"profile_photo": request.user.profile_photo},
            status=status.HTTP_200_OK,
        )

    # Change the current user's password (requires old password)
    @action(
        detail=False,
        methods=["post"],
        url_path="change-password",
        permission_classes=[IsAuthenticated],
    )
    def change_password(self, request):
        serializer = ChangePasswordSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)

        request.user.set_password(serializer.validated_data["new_password"])
        request.user.save(update_fields=["password"])

        return Response(
            {"detail": "Password changed successfully."},
            status=status.HTTP_200_OK,
        )

    # ------------------------------------------
    # DELETE MULTIPLE USERS
    # ------------------------------------------
    @action(detail=False, methods=["post"])
    def bulk_delete(self, request):
        ids = request.data.get("ids", [])

        if not ids or not isinstance(ids, list):
            return Response(
                {"detail": "Provide a list of user IDs."},
                status=status.HTTP_400_BAD_REQUEST
            )

        deleted_count, _ = User.objects.filter(id__in=ids).delete()

        return Response(
            {"deleted": deleted_count},
            status=status.HTTP_200_OK
        )


class RoleViewSet(viewsets.ModelViewSet):
    queryset = Role.objects.all().order_by("name")
    serializer_class = RoleSerializer

    filterset_class = RoleFilter
    filter_backends = [OrderingFilter]
    ordering_fields = ["id", "name"]

    required_permission = "USER_MANAGEMENT"
    permission_classes = [IsAuthenticated, HasPermissionCode]

    @action(detail=False, methods=["post"])
    def bulk_delete(self, request):
        ids = request.data.get("ids", [])

        if not ids or not isinstance(ids, list):
            return Response(
                {"detail": "Provide a list of role IDs."},
                status=status.HTTP_400_BAD_REQUEST
            )

        deleted_count, _ = Role.objects.filter(id__in=ids).delete()

        return Response(
            {"deleted": deleted_count},
            status=status.HTTP_200_OK
        )


class PermissionViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Read-only API for permissions.
    Only supports: list (GET) and retrieve (GET /{id}/)
    """
    queryset = Permission.objects.all().order_by("module", "code")
    serializer_class = PermissionSerializer
    filterset_class = PermissionFilter
