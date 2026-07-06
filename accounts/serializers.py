from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers
from accounts.models import User, Role, Permission


class UserSerializer(serializers.ModelSerializer):
    roles = serializers.PrimaryKeyRelatedField(
        queryset=Role.objects.all(),
        many=True,
        required=False
    )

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
            "is_active",
            "created_at",
            "updated_at",
            "password",
        ]
        extra_kwargs = {
            "password": {"write_only": True},
            "created_at": {"read_only": True},
            "updated_at": {"read_only": True},
        }

    def create(self, validated_data):
        request = self.context.get("request")
        roles = validated_data.pop("roles", [])
        password = validated_data.pop("password", None)

        user = User.objects.create(**validated_data)

        if password:
            user.set_password(password)
            user.save()

        # Only authenticated users with USER_MANAGEMENT permission can assign roles.
        # Otherwise, force the created user to be a Student (role id=2).
        can_assign_roles = (
            request is not None
            and getattr(request, "user", None) is not None
            and request.user.is_authenticated
            and request.user.has_permission_code("USER_MANAGEMENT")
        )

        if can_assign_roles:
            # If admin didn't send roles, default to Student.
            if not roles:
                student_role = Role.objects.filter(pk=2).first()
                if student_role:
                    roles = [student_role]
        else:
            student_role = Role.objects.filter(pk=2).first()
            if not student_role:
                raise serializers.ValidationError(
                    {"roles": "Student role (id=2) is missing. Please seed roles first."}
                )
            roles = [student_role]

        user.roles.set(roles)

        return user

    def update(self, instance, validated_data):
        roles = validated_data.pop("roles", None)
        password = validated_data.pop("password", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        if password:
            instance.set_password(password)

        instance.save()

        # If roles field is sent
        if roles is not None:
            instance.roles.set(roles)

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