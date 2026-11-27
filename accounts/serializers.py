from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from rest_framework import serializers
from accounts.scoping import LEARNER_PERMISSION as LEARNER_PERMISSION_CODE
from accounts.models import User, Role, Permission, STUDENT_ROLE_CODE, SUPER_ADMIN_ROLE_CODE


def get_student_role():
    """
    Resolve the Student role without relying on a hardcoded primary key.

    Role.save() derives `code` from `name` (slugified, hyphens -> underscores),
    so the student role's code is "student". Fall back to a case-insensitive
    name match for databases seeded before `code` existed.
    """
    role = Role.objects.filter(code=STUDENT_ROLE_CODE).first()
    if role is None:
        role = Role.objects.filter(name__iexact="student").first()
    return role


def get_default_signup_institution():
    """Institution for self-registered users: settings.DEFAULT_SIGNUP_INSTITUTION_CODE."""
    from django.conf import settings
    from institutions.models import Institution

    code = getattr(settings, "DEFAULT_SIGNUP_INSTITUTION_CODE", "")
    if not code:
        return None
    return Institution.objects.filter(code=code).first()


def require_student_role():
    role = get_student_role()
    if role is None:
        raise serializers.ValidationError(
            {"roles": "The 'student' role is missing. Please seed roles first."}
        )
    return role


class UserSerializer(serializers.ModelSerializer):
    roles = serializers.PrimaryKeyRelatedField(
        queryset=Role.objects.all(),
        many=True,
        required=False
    )
    role_codes = serializers.SerializerMethodField()
    permission_codes = serializers.SerializerMethodField()
    is_super_admin = serializers.SerializerMethodField()

    # Fields only a user manager may set. Everyone else (public registrants,
    # users editing their own profile) gets them as read-only.
    MANAGER_ONLY_FIELDS = ("institution", "roles", "is_active", "profile_photo")

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "full_name",
            "email",
            "phone",
            "gender",
            "date_of_birth",
            "address",
            "institution",
            "profile_photo",
            "emergency_contact_name",
            "emergency_contact_phone",
            "roles",
            "role_codes",
            "permission_codes",
            "is_super_admin",
            "is_active",
            "created_at",
            "updated_at",
            "password",
        ]
        extra_kwargs = {
            # Required when registering, optional when editing an existing user
            # (see __init__ below).
            "password": {"write_only": True, "required": True},
            "created_at": {"read_only": True},
            "updated_at": {"read_only": True},
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Password is only mandatory on create.
        if self.instance is not None or getattr(self, "partial", False):
            self.fields["password"].required = False

        # is_staff/is_superuser are not in Meta.fields at all. Institution,
        # roles, activation and the profile photo URL (which has its own
        # verified upload flow) are only writable by user managers - otherwise
        # a public registrant could place themselves inside any institution's
        # data scope.
        if not self._caller_can_manage_users():
            for name in self.MANAGER_ONLY_FIELDS:
                self.fields[name].read_only = True

    def _caller_can_manage_users(self) -> bool:
        request = self.context.get("request")
        user = getattr(request, "user", None)
        return bool(
            request is not None
            and user is not None
            and user.is_authenticated
            and user.has_permission_code("USER_MANAGEMENT")
        )

    def _include_rbac(self, obj) -> bool:
        # Only expose a user's effective permission set to themselves or to a
        # user manager.
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return False
        return user.pk == obj.pk or self._caller_can_manage_users()

    def get_role_codes(self, obj):
        if not self._include_rbac(obj):
            return []
        return sorted(obj.role_codes)

    def get_permission_codes(self, obj):
        if not self._include_rbac(obj):
            return []
        return obj.effective_permission_codes()

    def get_is_super_admin(self, obj):
        return bool(self._include_rbac(obj) and obj.is_super_admin)

    def validate_roles(self, roles):
        """
        Block privilege escalation through role assignment:
        - only super admins may grant the super_admin role;
        - nobody may grant a role carrying permissions they don't hold;
        - non-super-admins cannot change their own roles.
        """
        request = self.context.get("request")
        caller = getattr(request, "user", None)
        if caller is None or not caller.is_authenticated or caller.is_super_admin:
            return roles

        if self.instance is not None and self.instance.pk == caller.pk:
            current = set(self.instance.roles.values_list("pk", flat=True))
            if current != {r.pk for r in roles}:
                raise serializers.ValidationError("You cannot change your own roles.")
            return roles

        held = caller.permission_codes
        for role in roles:
            if role.code == SUPER_ADMIN_ROLE_CODE:
                raise serializers.ValidationError(
                    "Only a super admin can assign the super admin role."
                )
            granted = set(role.permissions.values_list("code", flat=True))
            if role.code == STUDENT_ROLE_CODE and granted <= {LEARNER_PERMISSION_CODE}:
                continue
            missing = granted - held
            if missing:
                raise serializers.ValidationError(
                    f"You cannot assign the '{role.name}' role: it grants permissions you do not hold."
                )
        return roles

    def validate_institution(self, institution):
        request = self.context.get("request")
        caller = getattr(request, "user", None)
        if (
            institution is not None
            and caller is not None
            and caller.is_authenticated
            and not caller.is_super_admin
            and institution.pk != caller.institution_id
        ):
            raise serializers.ValidationError(
                "You can only assign users to your own institution."
            )
        return institution

    def validate_password(self, value):
        """
        Run Django's configured password validators. Without this, public
        registration accepts a one-character password.
        """
        validate_password(value, user=self.instance)
        return value

    def create(self, validated_data):
        roles = validated_data.pop("roles", [])
        password = validated_data.pop("password", None)

        # Only authenticated users with USER_MANAGEMENT permission can assign roles.
        # Everyone else is forced to the Student role.
        can_assign_roles = self._caller_can_manage_users()

        caller = self.context["request"].user if self.context.get("request") else None

        if can_assign_roles:
            # If admin didn't send roles, default to Student.
            if not roles:
                student_role = get_student_role()
                roles = [student_role] if student_role else []
            # Institution admins create users inside their own institution.
            if validated_data.get("institution") is None and not caller.is_super_admin:
                validated_data["institution"] = caller.institution
        else:
            roles = [require_student_role()]
            # Public registrants never choose their institution; they land in
            # the deployment's default one (if configured) so its admins can
            # see and enroll them.
            validated_data["institution"] = get_default_signup_institution()

        # Creating the user and assigning roles must succeed or fail together,
        # otherwise a failure leaves a login-capable user with no roles.
        with transaction.atomic():
            user = User.objects.create(**validated_data)

            if password:
                user.set_password(password)
                user.save(update_fields=["password"])

            user.roles.set(roles)

        return user

    def update(self, instance, validated_data):
        roles = validated_data.pop("roles", None)
        password = validated_data.pop("password", None)

        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)

            if password:
                instance.set_password(password)

            instance.save()

            # If roles field is sent
            if roles is not None:
                instance.roles.set(roles)
                instance.invalidate_rbac_cache()

        return instance


PROFILE_PHOTO_MAX_SIZE = 5 * 1024 * 1024


class InitiateProfilePhotoUploadSerializer(serializers.Serializer):
    filename = serializers.CharField(max_length=255)
    content_type = serializers.CharField(max_length=100)
    size_bytes = serializers.IntegerField(min_value=1)

    def validate_content_type(self, value):
        if not value.startswith("image/"):
            raise serializers.ValidationError("Only image uploads are allowed.")
        return value

    def validate_size_bytes(self, value):
        if value > PROFILE_PHOTO_MAX_SIZE:
            raise serializers.ValidationError(
                f"File exceeds the maximum allowed size of {PROFILE_PHOTO_MAX_SIZE} bytes."
            )
        return value


class ConfirmProfilePhotoUploadSerializer(serializers.Serializer):
    key = serializers.CharField(max_length=500)


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True)

    def validate_old_password(self, value):
        user = self.context["request"].user
        if not user.check_password(value):
            raise serializers.ValidationError("Old password is incorrect.")
        return value

    def validate_new_password(self, value):
        validate_password(value, user=self.context["request"].user)
        return value


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()


class ResetPasswordSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True)

    def validate_new_password(self, value):
        validate_password(value)
        return value


class RoleSerializer(serializers.ModelSerializer):
    permissions = serializers.PrimaryKeyRelatedField(
        queryset=Permission.objects.all(),
        many=True,
        required=False
    )

    class Meta:
        model = Role
        fields = [
            "id",
            "name",
            "code",
            "description",
            "permissions",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["code", "created_at", "updated_at"]

    def validate_permissions(self, perms):
        # A role manager can only bundle permissions they hold themselves,
        # otherwise they could mint a role more powerful than their own.
        request = self.context.get("request")
        caller = getattr(request, "user", None)
        if caller is None or not caller.is_authenticated or caller.is_super_admin:
            return perms
        missing = {p.code for p in perms} - caller.permission_codes
        if missing:
            raise serializers.ValidationError(
                f"You cannot grant permissions you do not hold: {', '.join(sorted(missing))}"
            )
        return perms

    def validate(self, attrs):
        if self.instance is not None and self.instance.code == SUPER_ADMIN_ROLE_CODE:
            request = self.context.get("request")
            caller = getattr(request, "user", None)
            if caller is None or not caller.is_super_admin:
                raise serializers.ValidationError("Only a super admin can edit the super admin role.")
        return attrs

    def create(self, validated_data):
        perms = validated_data.pop("permissions", [])
        role = Role.objects.create(**validated_data)
        if perms:
            role.permissions.set(perms)
        return role

    def update(self, instance, validated_data):
        perms = validated_data.pop("permissions", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()

        if perms is not None:
            instance.permissions.set(perms)

        return instance


class PermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Permission
        fields = [
            "id",
            "code",
            "module",
            "description",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]