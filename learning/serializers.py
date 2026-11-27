from rest_framework import serializers

from courses.models import CourseContent

from .models import Bookmark, Certificate, LessonNote, LessonProgress
from .services import accessible_contents


class _AccessibleContentField(serializers.PrimaryKeyRelatedField):
    """A lesson reference limited to what the caller may open."""

    def get_queryset(self):
        request = self.context.get("request")
        if request is None or not request.user.is_authenticated:
            return CourseContent.objects.none()
        return accessible_contents(request.user)


class LessonProgressSerializer(serializers.ModelSerializer):
    course = serializers.IntegerField(source="content.module.course_id", read_only=True)
    module = serializers.IntegerField(source="content.module_id", read_only=True)

    class Meta:
        model = LessonProgress
        fields = [
            "id", "content", "module", "course", "status", "progress_percent",
            "last_position_seconds", "duration_seconds", "time_spent_seconds",
            "started_at", "completed_at", "updated_at",
        ]
        read_only_fields = fields


class HeartbeatSerializer(serializers.Serializer):
    content = _AccessibleContentField()
    position_seconds = serializers.IntegerField(min_value=0, max_value=60 * 60 * 24, required=False)
    duration_seconds = serializers.IntegerField(min_value=1, max_value=60 * 60 * 24, required=False)
    delta_seconds = serializers.IntegerField(min_value=0, max_value=3600, required=False, default=0)
    progress_percent = serializers.IntegerField(min_value=0, max_value=100, required=False)


class ContentRefSerializer(serializers.Serializer):
    content = _AccessibleContentField()


class _ContentInfoMixin(serializers.Serializer):
    content_title = serializers.CharField(source="content.title", read_only=True)
    content_type = serializers.CharField(source="content.content_type", read_only=True)
    course = serializers.IntegerField(source="content.module.course_id", read_only=True)
    course_title = serializers.CharField(source="content.module.course.title", read_only=True)


class LessonNoteSerializer(_ContentInfoMixin, serializers.ModelSerializer):
    content = _AccessibleContentField()

    class Meta:
        model = LessonNote
        fields = [
            "id", "content", "content_title", "content_type", "course", "course_title",
            "body", "video_seconds", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_body(self, value):
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("A note can't be empty.")
        return value

    def update(self, instance, validated_data):
        validated_data.pop("content", None)  # a note stays on its lesson
        return super().update(instance, validated_data)


class BookmarkSerializer(_ContentInfoMixin, serializers.ModelSerializer):
    content = _AccessibleContentField()

    class Meta:
        model = Bookmark
        fields = ["id", "content", "content_title", "content_type", "course", "course_title", "label", "created_at"]
        read_only_fields = ["id", "created_at"]

    def validate(self, attrs):
        request = self.context["request"]
        content = attrs.get("content")
        if self.instance is None and Bookmark.objects.filter(user=request.user, content=content).exists():
            raise serializers.ValidationError({"content": "This lesson is already bookmarked."})
        return attrs

    def update(self, instance, validated_data):
        validated_data.pop("content", None)
        return super().update(instance, validated_data)


class CertificateSerializer(serializers.ModelSerializer):
    course_offering = serializers.IntegerField(source="enrollment.course_offering_id", read_only=True)
    course = serializers.IntegerField(source="enrollment.course_offering.course_id", read_only=True)

    class Meta:
        model = Certificate
        fields = [
            "id", "code", "enrollment", "course_offering", "course", "student",
            "student_name", "course_title", "course_code", "institution_name", "term_name",
            "issue_date", "grade", "completion_percent",
            "is_revoked", "revoked_at", "revoked_reason", "created_at",
        ]
        read_only_fields = fields


class PublicCertificateSerializer(serializers.ModelSerializer):
    """What anyone holding the code may see - nothing beyond the printed certificate."""

    status = serializers.SerializerMethodField()

    class Meta:
        model = Certificate
        fields = ["code", "status", "student_name", "course_title", "institution_name", "issue_date"]

    def get_status(self, obj):
        return "revoked" if obj.is_revoked else "valid"

    def to_representation(self, instance):
        if instance.is_revoked:
            return {"code": instance.code, "status": "revoked"}
        return super().to_representation(instance)


class IssueCertificatesSerializer(serializers.Serializer):
    enrollments = serializers.ListField(
        child=serializers.IntegerField(min_value=1), min_length=1, max_length=500, required=False
    )
    course_offering = serializers.IntegerField(min_value=1, required=False)
    force = serializers.BooleanField(default=False, help_text="Issue even when not eligible.")

    def validate(self, attrs):
        if not attrs.get("enrollments") and not attrs.get("course_offering"):
            raise serializers.ValidationError("Provide enrollments or a course_offering.")
        return attrs


class RevokeSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")
