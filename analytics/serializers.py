from rest_framework import serializers

from .models import AuditLog


class AuditLogSerializer(serializers.ModelSerializer):
    actor = serializers.SerializerMethodField()
    institution = serializers.SerializerMethodField()

    class Meta:
        model = AuditLog
        fields = [
            "id", "actor", "institution", "action", "target_type", "target_id",
            "summary", "changes", "ip_address", "created_at",
        ]

    def get_actor(self, obj):
        if obj.actor is None:
            return None
        return {"id": obj.actor_id, "name": obj.actor.full_name or obj.actor.username, "username": obj.actor.username}

    def get_institution(self, obj):
        if obj.institution is None:
            return None
        return {"id": obj.institution_id, "name": obj.institution.name}
