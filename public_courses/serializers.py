from rest_framework import serializers
from .models import PublicCourse


class PublicCourseSerializer(serializers.ModelSerializer):
    class Meta:
        model = PublicCourse
        fields = '__all__'
        read_only_fields = ('created_at', 'updated_at')
