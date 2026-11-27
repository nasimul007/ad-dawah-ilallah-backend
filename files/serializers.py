from rest_framework import serializers

from files.models import FileUpload
from files.upload_registry import ATTACHMENT_PURPOSES, IMAGE_PURPOSES


class InitiateUploadSerializer(serializers.Serializer):
    filename = serializers.CharField(max_length=255)
    content_type = serializers.CharField(max_length=100)
    size_bytes = serializers.IntegerField(min_value=1)
    used_for = serializers.ChoiceField(choices=list(ATTACHMENT_PURPOSES.keys()))
    entity_id = serializers.IntegerField()

    def validate(self, attrs):
        purpose = ATTACHMENT_PURPOSES[attrs["used_for"]]
        if attrs["size_bytes"] > purpose.max_size:
            raise serializers.ValidationError(
                f"File exceeds the maximum allowed size of {purpose.max_size} bytes."
            )
        return attrs


class ConfirmUploadResponseSerializer(serializers.ModelSerializer):
    # Access-checked download endpoint, never the raw storage URL.
    url = serializers.SerializerMethodField()

    def get_url(self, obj):
        from files.urls_helpers import file_download_url
        return file_download_url(self.context.get("request"), obj.pk)

    class Meta:
        model = FileUpload
        fields = [
            "id",
            "original_filename",
            "url",
            "mime_type",
            "size_bytes",
            "used_for",
            "entity_id",
            "status",
        ]
        read_only_fields = fields


class InitiateImageUploadSerializer(serializers.Serializer):
    filename = serializers.CharField(max_length=255)
    content_type = serializers.CharField(max_length=100)
    size_bytes = serializers.IntegerField(min_value=1)
    purpose = serializers.ChoiceField(choices=list(IMAGE_PURPOSES.keys()))

    def validate(self, attrs):
        purpose = IMAGE_PURPOSES[attrs["purpose"]]
        if attrs["size_bytes"] > purpose.max_size:
            raise serializers.ValidationError(
                f"File exceeds the maximum allowed size of {purpose.max_size} bytes."
            )
        return attrs


class ConfirmImageUploadSerializer(serializers.Serializer):
    key = serializers.CharField(max_length=500)
    purpose = serializers.ChoiceField(choices=list(IMAGE_PURPOSES.keys()))
