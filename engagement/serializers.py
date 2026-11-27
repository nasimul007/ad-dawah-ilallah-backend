from django.utils import timezone
from rest_framework import serializers

from .models import (
    EMAIL_GROUPS, Announcement, CourseReview, LessonAnswer, LessonQuestion, Notification,
    NotificationPreference,
)


class UserMiniSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    full_name = serializers.CharField()
    profile_photo = serializers.CharField(allow_null=True)


def _user(u):
    if u is None:
        return None
    return {"id": u.id, "full_name": u.full_name or u.username, "profile_photo": u.profile_photo}


class NotificationSerializer(serializers.ModelSerializer):
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = ["id", "kind", "title", "body", "link", "data", "read_at", "is_read", "created_at"]
        read_only_fields = fields

    def get_is_read(self, obj):
        return obj.read_at is not None


class NotificationPreferenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationPreference
        fields = ["email_enabled", "email_groups", "updated_at"]
        read_only_fields = ["updated_at"]

    def validate_email_groups(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Must be an object of group -> boolean.")
        unknown = set(value) - set(EMAIL_GROUPS)
        if unknown:
            raise serializers.ValidationError(f"Unknown groups: {', '.join(sorted(unknown))}")
        return {k: bool(v) for k, v in value.items()}

    def to_representation(self, instance):
        data = super().to_representation(instance)
        groups = instance.email_groups or {}
        data["email_groups"] = {g: bool(groups.get(g, True)) for g in EMAIL_GROUPS}
        return data


# ---------------------------------------------------------------- announcements

class AnnouncementSerializer(serializers.ModelSerializer):
    author = serializers.SerializerMethodField()
    offering_label = serializers.SerializerMethodField()
    is_published = serializers.SerializerMethodField()
    is_seen = serializers.SerializerMethodField()
    seen_count = serializers.SerializerMethodField()
    can_edit = serializers.SerializerMethodField()
    publish_at = serializers.DateTimeField(required=False)

    class Meta:
        model = Announcement
        fields = [
            "id", "institution", "course_offering", "offering_label", "title", "body", "pinned",
            "publish_at", "send_email", "author", "is_published", "is_seen", "seen_count",
            "can_edit", "created_at", "updated_at",
        ]
        read_only_fields = ["institution", "author", "created_at", "updated_at"]

    def _req_user(self):
        req = self.context.get("request")
        return getattr(req, "user", None)

    def get_author(self, obj):
        return _user(obj.author)

    def get_offering_label(self, obj):
        o = obj.course_offering
        if o is None:
            return None
        label = f"{o.course.code} - {o.course.title}"
        if o.section_code:
            label += f" ({o.section_code})"
        return label

    def get_is_published(self, obj):
        return obj.publish_at <= timezone.now()

    def get_is_seen(self, obj):
        seen = self.context.get("seen_ids")
        if seen is not None:
            return obj.pk in seen
        user = self._req_user()
        return bool(user and obj.reads.filter(user=user).exists())

    def get_seen_count(self, obj):
        if not self.context.get("staff_view"):
            return None
        return getattr(obj, "seen_total", None) if hasattr(obj, "seen_total") else obj.reads.count()

    def get_can_edit(self, obj):
        from .access import can_edit_announcement

        user = self._req_user()
        return bool(user and user.is_authenticated and can_edit_announcement(user, obj))

    def validate(self, attrs):
        from .access import can_announce_institution, can_announce_offering

        user = self._req_user()
        offering = attrs.get("course_offering", getattr(self.instance, "course_offering", None))
        if offering is None:
            inst_id = self.instance.institution_id if self.instance else user.institution_id
            if not can_announce_institution(user, inst_id):
                raise serializers.ValidationError(
                    {"course_offering": "You can only post to offerings you teach."}
                )
        elif not can_announce_offering(user, offering):
            raise serializers.ValidationError(
                {"course_offering": "You cannot post to this offering."}
            )
        if self.instance is None and not attrs.get("publish_at"):
            attrs["publish_at"] = timezone.now()
        return attrs


# ---------------------------------------------------------------- Q&A

class LessonAnswerSerializer(serializers.ModelSerializer):
    author = serializers.SerializerMethodField()
    upvotes = serializers.SerializerMethodField()
    has_upvoted = serializers.SerializerMethodField()
    is_accepted = serializers.SerializerMethodField()
    is_mine = serializers.SerializerMethodField()

    class Meta:
        model = LessonAnswer
        fields = [
            "id", "question", "body", "author", "author_is_staff", "upvotes", "has_upvoted",
            "is_accepted", "is_hidden", "is_mine", "created_at", "updated_at",
        ]
        read_only_fields = ["author_is_staff", "is_hidden", "created_at", "updated_at"]

    def get_author(self, obj):
        return _user(obj.author)

    def get_upvotes(self, obj):
        return getattr(obj, "vote_total", None) if hasattr(obj, "vote_total") else obj.votes.count()

    def get_has_upvoted(self, obj):
        voted = self.context.get("answer_votes")
        if voted is not None:
            return obj.pk in voted
        user = self.context["request"].user
        return obj.votes.filter(user=user).exists()

    def get_is_accepted(self, obj):
        return obj.question.accepted_answer_id == obj.pk

    def get_is_mine(self, obj):
        return obj.author_id == self.context["request"].user.id


class LessonQuestionSerializer(serializers.ModelSerializer):
    author = serializers.SerializerMethodField()
    upvotes = serializers.SerializerMethodField()
    has_upvoted = serializers.SerializerMethodField()
    answer_count = serializers.SerializerMethodField()
    answers = serializers.SerializerMethodField()
    is_mine = serializers.SerializerMethodField()
    can_accept = serializers.SerializerMethodField()

    class Meta:
        model = LessonQuestion
        fields = [
            "id", "content", "title", "body", "author", "upvotes", "has_upvoted", "answer_count",
            "accepted_answer", "answers", "is_hidden", "is_mine", "can_accept",
            "created_at", "updated_at",
        ]
        read_only_fields = ["accepted_answer", "is_hidden", "created_at", "updated_at"]

    def get_author(self, obj):
        return _user(obj.author)

    def get_upvotes(self, obj):
        return getattr(obj, "vote_total", None) if hasattr(obj, "vote_total") else obj.votes.count()

    def get_has_upvoted(self, obj):
        voted = self.context.get("question_votes")
        if voted is not None:
            return obj.pk in voted
        return obj.votes.filter(user=self.context["request"].user).exists()

    def _visible_answers(self, obj):
        answers = list(obj.answers.all())
        if not self.context.get("moderator"):
            answers = [a for a in answers if not a.is_hidden]
        return answers

    def get_answer_count(self, obj):
        return len(self._visible_answers(obj))

    def get_answers(self, obj):
        answers = self._visible_answers(obj)
        # accepted first, then by upvotes, then oldest
        answers.sort(key=lambda a: (
            a.pk != obj.accepted_answer_id, -len(a.votes.all()), a.created_at,
        ))
        return LessonAnswerSerializer(answers, many=True, context=self.context).data

    def get_is_mine(self, obj):
        return obj.author_id == self.context["request"].user.id

    def get_can_accept(self, obj):
        user = self.context["request"].user
        return obj.author_id == user.id or bool(self.context.get("course_staff"))


# ---------------------------------------------------------------- reviews

class CourseReviewSerializer(serializers.ModelSerializer):
    student = serializers.SerializerMethodField()
    is_mine = serializers.SerializerMethodField()
    rating = serializers.IntegerField(min_value=1, max_value=5)

    class Meta:
        model = CourseReview
        fields = [
            "id", "course", "student", "rating", "text", "is_hidden", "is_mine",
            "created_at", "updated_at",
        ]
        read_only_fields = ["is_hidden", "created_at", "updated_at"]

    def get_student(self, obj):
        u = obj.student
        return {"id": u.id, "full_name": u.full_name or u.username, "profile_photo": u.profile_photo}

    def get_is_mine(self, obj):
        req = self.context.get("request")
        user = getattr(req, "user", None)
        return bool(user and user.is_authenticated and obj.student_id == user.id)

    def validate_text(self, value):
        return (value or "").strip()[:5000]
