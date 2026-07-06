from rest_framework import serializers
from academics.models import Course
from courses.models import Module, CourseContent


class CourseContentSerializer(serializers.ModelSerializer):
    """Serializer for CourseContent"""
    
    class Meta:
        model = CourseContent
        fields = [
            "id",
            "module",
            "title",
            "content_type",
            "content",
            "file_url",
            "duration_minutes",
            "order",
            "is_free",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]


class ModuleSerializer(serializers.ModelSerializer):
    """Serializer for Module with nested contents"""
    contents = CourseContentSerializer(many=True, read_only=True)
    contents_count = serializers.IntegerField(source='contents.count', read_only=True)
    
    class Meta:
        model = Module
        fields = [
            "id",
            "course",
            "title",
            "description",
            "order",
            "contents",
            "contents_count",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

