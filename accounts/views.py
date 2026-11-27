from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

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
from rest_framework.exceptions import PermissionDenied
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from utils.r2_service import R2Service, build_key
from accounts.auth_views import _client_ip, _set_auth_cookies
from accounts.models import STUDENT_ROLE_CODE, SUPER_ADMIN_ROLE_CODE
from utils.turnstile import verify_turnstile

PROFILE_PHOTO_PREFIX = "profile_photos"

# Fields a user may change on their own account via PATCH /users/me/.
SELF_EDITABLE_FIELDS = (
    "full_name", "email", "phone", "gender", "date_of_birth", "address",
    "emergency_contact_name", "emergency_contact_phone",
)
PROTECTED_ROLE_CODES = (STUDENT_ROLE_CODE, SUPER_ADMIN_ROLE_CODE)


def _coerce_ids(raw):
    """
    Split a submitted `ids` payload into clean integers and rejected values.

    Returns (ids, invalid).
    """
    ids, invalid = [], []
    for value in raw:
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            invalid.append(value)
            continue
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            invalid.append(value)
    return ids, invalid


class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all().order_by("-id")
    serializer_class = UserSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = UserFilter
    ordering_fields = ["id", "username", "full_name", "created_at"]

    required_permission = "USER_MANAGEMENT"
    permission_classes = [IsAuthenticated, HasPermissionCode]

    def get_queryset(self):
        """
        User managers see users of their own institution only; super admins
        see everyone.
        """
        qs = User.objects.all().order_by("-id").prefetch_related("roles")
        user = self.request.user
        if not user.is_authenticated:
            return qs.none()
        if user.is_super_admin:
            return qs
        if not user.institution_id:
            return qs.filter(pk=user.pk)
        return qs.filter(institution_id=user.institution_id)

    def _assert_can_modify(self, target):
        caller = self.request.user
        if caller.is_super_admin:
            return
        if target.is_superuser or target.is_super_admin:
            raise PermissionDenied("Only a super admin can modify a super admin account.")

    def perform_update(self, serializer):
        self._assert_can_modify(serializer.instance)
        serializer.save()

    def perform_destroy(self, instance):
        if instance.pk == self.request.user.pk:
            raise PermissionDenied("You cannot delete your own account.")
        self._assert_can_modify(instance)
        instance.delete()

    def get_permissions(self):
        """
        Allow public access (AllowAny) for user creation (POST),
        but require authentication and permission for other actions.
        """
        if self.action == 'create':
            return [AllowAny()]
        return super().get_permissions()

    def get_throttles(self):
        """
        Public registration is unauthenticated and creates rows, so it gets its
        own (much tighter) scoped rate limit. Everything else keeps the
        project-wide anon/user throttles.
        """
        if self.action == 'create':
            # ScopedRateThrottle reads `view.throttle_scope`.
            self.throttle_scope = "registration"
            return [ScopedRateThrottle()]
        return super().get_throttles()

    def create(self, request, *args, **kwargs):
        # Staff creating accounts from the admin UI are already authenticated and
        # authorized; the bot challenge only applies to public self-registration.
        caller = request.user
        is_staff_create = bool(
            caller and caller.is_authenticated
            and (caller.is_super_admin or caller.has_permission_code("USER_MANAGEMENT"))
        )
        turnstile_token = request.data.get('cf_turnstile_response', '')
        if not is_staff_create and not verify_turnstile(turnstile_token, _client_ip(request)):
            return Response(
                {"detail": "Security verification failed. Please complete the challenge."},
                status=status.HTTP_400_BAD_REQUEST
            )
        return super().create(request, *args, **kwargs)

    # Endpoint to get the current authenticated user
    @action(detail=False, methods=["get", "patch"], permission_classes=[IsAuthenticated])
    def me(self, request):
        """
        GET   -> the current user, incl. role_codes / permission_codes.
        PATCH -> self-service profile edit. Only personal fields are
                 accepted; roles, institution, activation and the photo URL
                 can't be changed here (see SELF_EDITABLE_FIELDS).
        """
        if request.method == "PATCH":
            data = {k: v for k, v in request.data.items() if k in SELF_EDITABLE_FIELDS}
            serializer = self.get_serializer(request.user, data=data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return Response(serializer.data)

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

        user = request.user
        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password"])

        # Revoke every existing session (e.g. a stolen refresh token on
        # another device), then re-issue fresh cookies for this one.
        for token in OutstandingToken.objects.filter(user=user):
            BlacklistedToken.objects.get_or_create(token=token)

        refresh = RefreshToken.for_user(user)
        response = Response(
            {"detail": "Password changed successfully."},
            status=status.HTTP_200_OK,
        )
        return _set_auth_cookies(response, access=refresh.access_token, refresh=refresh)

    # ------------------------------------------
    # DELETE MULTIPLE USERS
    # ------------------------------------------
    @action(detail=False, methods=["post"])
    def bulk_delete(self, request):
        """
        Delete several users at once.

        Guarded so a user-manager cannot wipe out their own account or
        escalate into removing super admins. Anything blocked is reported
        back with a reason instead of being silently skipped.
        """
        raw_ids = request.data.get("ids", [])

        if not raw_ids or not isinstance(raw_ids, list):
            return Response(
                {"detail": "Provide a list of user IDs."},
                status=status.HTTP_400_BAD_REQUEST
            )

        ids, invalid = _coerce_ids(raw_ids)

        if invalid:
            return Response(
                {
                    "detail": "User IDs must be integers.",
                    "invalid_ids": invalid,
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        requester_is_super_admin = request.user.is_super_admin
        blocked = []
        deletable = []

        candidates = self.get_queryset().filter(id__in=ids)
        found_ids = set()

        for user in candidates:
            found_ids.add(user.id)

            if user.id == request.user.id:
                blocked.append({"id": user.id, "reason": "Cannot delete your own account."})
                continue

            is_protected = user.is_superuser or user.roles.filter(
                code=SUPER_ADMIN_ROLE_CODE
            ).exists()

            if is_protected and not requester_is_super_admin:
                blocked.append({
                    "id": user.id,
                    "reason": "Only a super admin can delete a super admin account.",
                })
                continue

            deletable.append(user.id)

        for missing_id in [i for i in ids if i not in found_ids]:
            blocked.append({"id": missing_id, "reason": "User not found."})

        if blocked:
            return Response(
                {
                    "detail": "No users were deleted because some IDs are not allowed.",
                    "blocked": blocked,
                    "deletable": deletable,
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # .delete() returns the total row count including m2m rows, so report
        # the number of user records instead.
        User.objects.filter(id__in=deletable).delete()

        return Response(
            {"deleted": len(deletable), "ids": deletable},
            status=status.HTTP_200_OK
        )


class RoleViewSet(viewsets.ModelViewSet):
    queryset = Role.objects.all().order_by("name")
    serializer_class = RoleSerializer

    filterset_class = RoleFilter
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    ordering_fields = ["id", "name"]

    required_permission = "USER_MANAGEMENT"
    permission_classes = [IsAuthenticated, HasPermissionCode]

    @action(detail=False, methods=["post"])
    def bulk_delete(self, request):
        """
        Delete several roles at once.

        Refuses to delete the built-in student / super_admin roles, and any
        role that still has users assigned - dropping those would silently
        strip permissions from live accounts.
        """
        raw_ids = request.data.get("ids", [])

        if not raw_ids or not isinstance(raw_ids, list):
            return Response(
                {"detail": "Provide a list of role IDs."},
                status=status.HTTP_400_BAD_REQUEST
            )

        ids, invalid = _coerce_ids(raw_ids)

        if invalid:
            return Response(
                {
                    "detail": "Role IDs must be integers.",
                    "invalid_ids": invalid,
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        blocked = []
        deletable = []
        found_ids = set()

        for role in Role.objects.filter(id__in=ids):
            found_ids.add(role.id)

            if role.code in PROTECTED_ROLE_CODES:
                blocked.append({
                    "id": role.id,
                    "reason": f"The '{role.code}' role is required by the system.",
                })
                continue

            assigned = role.users.count()
            if assigned:
                blocked.append({
                    "id": role.id,
                    "reason": f"Role still has {assigned} user(s) assigned.",
                })
                continue

            deletable.append(role.id)

        for missing_id in [i for i in ids if i not in found_ids]:
            blocked.append({"id": missing_id, "reason": "Role not found."})

        if blocked:
            return Response(
                {
                    "detail": "No roles were deleted because some IDs are not allowed.",
                    "blocked": blocked,
                    "deletable": deletable,
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        Role.objects.filter(id__in=deletable).delete()

        return Response(
            {"deleted": len(deletable), "ids": deletable},
            status=status.HTTP_200_OK
        )


class PermissionViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Read-only API for permissions.
    Only supports: list (GET) and retrieve (GET /{id}/)
    """
    queryset = Permission.objects.all().order_by("module", "code")
    serializer_class = PermissionSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = PermissionFilter
    ordering_fields = ["id", "code", "module"]
