from decimal import Decimal

from django.db import transaction
from rest_framework import serializers

from accounts.scoping import same_institution
from files.models import FileUpload

from . import services
from .models import (
    Exam, ExamAttempt, ExamSection, Question, QuestionBank, QuestionOption,
)


def _user(context):
    request = context.get("request")
    return getattr(request, "user", None)


def offering_label(offering):
    if offering is None:
        return ""
    course = offering.course
    term = getattr(offering, "academic_term", None)
    parts = [f"{course.code} · {course.title}"]
    if offering.section_code:
        parts.append(offering.section_code)
    if term is not None:
        parts.append(term.name)
    return " — ".join(parts)


# ---------------------------------------------------------------------------
# Authoring
# ---------------------------------------------------------------------------

class QuestionOptionSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)

    class Meta:
        model = QuestionOption
        fields = ["id", "text", "is_correct", "order"]
        # The builder creates questions with empty option drafts that the
        # author fills in afterwards, so blank text must be accepted here.
        extra_kwargs = {"order": {"required": False}, "text": {"allow_blank": True}}


class QuestionSerializer(serializers.ModelSerializer):
    options = QuestionOptionSerializer(many=True, required=False)

    class Meta:
        model = Question
        fields = [
            "id", "exam", "section", "bank", "type", "prompt", "help_text", "required",
            "marks", "partial_credit", "negative_marks", "config", "explanation", "order",
            "options",
        ]
        extra_kwargs = {
            "order": {"required": False},
            "prompt": {"allow_blank": True},
        }

    def validate_marks(self, value):
        if value < 0:
            raise serializers.ValidationError("Marks cannot be negative.")
        return value

    def validate_negative_marks(self, value):
        if value < 0:
            raise serializers.ValidationError("Enter negative marking as a positive number.")
        return value

    def validate(self, attrs):
        user = _user(self.context)
        exam = attrs.get("exam", getattr(self.instance, "exam", None))
        bank = attrs.get("bank", getattr(self.instance, "bank", None))
        section = attrs.get("section", getattr(self.instance, "section", None))
        if bool(exam) == bool(bank):
            raise serializers.ValidationError("A question belongs to exactly one exam or one bank.")
        if self.instance is not None:
            if "exam" in attrs and attrs["exam"] != self.instance.exam:
                raise serializers.ValidationError({"exam": "A question cannot be moved to another exam."})
            if "bank" in attrs and attrs["bank"] != self.instance.bank:
                raise serializers.ValidationError({"bank": "A question cannot be moved to another bank."})
        if exam is not None and not services.can_author(user, exam):
            raise serializers.ValidationError({"exam": "You cannot edit this exam."})
        if bank is not None and not same_institution(user, bank.institution_id):
            raise serializers.ValidationError({"bank": "This bank belongs to another institution."})
        if section is not None and (exam is None or section.exam_id != exam.pk):
            raise serializers.ValidationError({"section": "Section belongs to another exam."})

        qtype = attrs.get("type", getattr(self.instance, "type", Question.MCQ))
        options = attrs.get("options")
        if options is not None and qtype in services.SINGLE_CHOICE_TYPES:
            if sum(1 for o in options if o.get("is_correct")) > 1:
                raise serializers.ValidationError(
                    {"options": "Only one option can be correct for this question type."}
                )
        config = attrs.get("config")
        if config is not None and not isinstance(config, dict):
            raise serializers.ValidationError({"config": "Must be an object."})
        if qtype == Question.SCALE and config is not None:
            lo, hi = config.get("min", 1), config.get("max", 5)
            try:
                lo, hi = int(lo), int(hi)
            except (TypeError, ValueError):
                raise serializers.ValidationError({"config": "Scale bounds must be whole numbers."})
            if not (0 <= lo < hi <= 10):
                raise serializers.ValidationError({"config": "Scale must run from 0/1 up to at most 10."})
        return attrs

    def _sync_options(self, question, options):
        keep = []
        existing = {o.pk: o for o in question.options.all()}
        for index, data in enumerate(options):
            oid = data.get("id")
            order = data.get("order", index)
            if oid and oid in existing:
                opt = existing[oid]
                opt.text = data.get("text", opt.text)
                opt.is_correct = data.get("is_correct", opt.is_correct)
                opt.order = order
                opt.save()
            else:
                opt = QuestionOption.objects.create(
                    question=question, text=data.get("text", ""),
                    is_correct=data.get("is_correct", False), order=order,
                )
            keep.append(opt.pk)
        question.options.exclude(pk__in=keep).delete()

    @transaction.atomic
    def create(self, validated_data):
        options = validated_data.pop("options", None)
        if "order" not in validated_data:
            validated_data["order"] = services.next_question_order(
                exam=validated_data.get("exam"), bank=validated_data.get("bank")
            )
        question = Question.objects.create(**validated_data)
        if options:
            self._sync_options(question, options)
        services.ensure_true_false_options(question)
        if question.exam_id:
            services.recompute_total(question.exam)
        return question

    @transaction.atomic
    def update(self, instance, validated_data):
        options = validated_data.pop("options", None)
        type_changed = "type" in validated_data and validated_data["type"] != instance.type
        question = super().update(instance, validated_data)
        if options is not None:
            self._sync_options(question, options)
        elif type_changed and question.type not in services.CHOICE_TYPES:
            question.options.all().delete()
        if type_changed and question.type == Question.TRUE_FALSE and options is None:
            question.options.all().delete()
        services.ensure_true_false_options(question)
        if question.exam_id:
            services.recompute_total(question.exam)
            services.regrade_question(question)
        return question


class ExamSectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExamSection
        fields = ["id", "exam", "title", "description", "order"]
        extra_kwargs = {"order": {"required": False}}

    def validate_exam(self, exam):
        if not services.can_author(_user(self.context), exam):
            raise serializers.ValidationError("You cannot edit this exam.")
        if self.instance is not None and exam != self.instance.exam:
            raise serializers.ValidationError("A section cannot be moved to another exam.")
        return exam

    def create(self, validated_data):
        if "order" not in validated_data:
            last = validated_data["exam"].sections.order_by("-order").values_list("order", flat=True).first()
            validated_data["order"] = 0 if last is None else last + 1
        return super().create(validated_data)


class QuestionBankSerializer(serializers.ModelSerializer):
    question_count = serializers.IntegerField(read_only=True, default=0)
    course_title = serializers.CharField(source="course.title", read_only=True, default="")

    class Meta:
        model = QuestionBank
        fields = [
            "id", "institution", "course", "course_title", "name", "description",
            "question_count", "created_at",
        ]
        read_only_fields = ["institution", "created_at"]

    def validate_course(self, course):
        user = _user(self.context)
        if course is not None and not same_institution(user, course.institution_id):
            raise serializers.ValidationError("This course belongs to another institution.")
        return course


class ExamSerializer(serializers.ModelSerializer):
    offering_label = serializers.SerializerMethodField()
    course_title = serializers.CharField(source="course_offering.course.title", read_only=True)
    question_count = serializers.SerializerMethodField()
    counts = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()

    class Meta:
        model = Exam
        fields = [
            "id", "institution", "course_offering", "offering_label", "course_title",
            "title", "description", "instructions", "status", "opens_at", "closes_at",
            "duration_minutes", "max_attempts", "shuffle_questions", "shuffle_options",
            "questions_per_attempt", "total_marks", "pass_marks", "weight_percent",
            "results_visibility", "results_published", "show_correct_answers", "share_token",
            "question_count", "counts", "can_manage", "created_at", "updated_at",
        ]
        read_only_fields = [
            "institution", "status", "total_marks", "results_published", "share_token",
            "created_at", "updated_at",
        ]

    def get_offering_label(self, obj):
        return offering_label(obj.course_offering)

    def get_question_count(self, obj):
        value = getattr(obj, "question_count", None)
        return value if value is not None else obj.questions.count()

    def get_counts(self, obj):
        counts = self.context.get("attempt_counts")
        if counts is not None:
            return counts.get(obj.pk)
        return services.attempt_counts([obj.pk])[obj.pk]

    def get_can_manage(self, obj):
        return services.can_author(_user(self.context), obj)

    def validate_course_offering(self, offering):
        user = _user(self.context)
        if not same_institution(user, offering.institution_id):
            raise serializers.ValidationError("This offering belongs to another institution.")
        if not services.can_work_on_offering(user, offering, services.AUTHOR_PERMISSION):
            raise serializers.ValidationError("You cannot create exams for this offering.")
        if self.instance is not None and offering != self.instance.course_offering \
                and self.instance.attempts.exists():
            raise serializers.ValidationError("The offering cannot change once students have attempted.")
        return offering

    def validate(self, attrs):
        get = lambda k: attrs.get(k, getattr(self.instance, k, None))  # noqa: E731
        opens, closes = get("opens_at"), get("closes_at")
        if opens and closes and closes <= opens:
            raise serializers.ValidationError({"closes_at": "Must be after the opening time."})
        if attrs.get("max_attempts") is not None and attrs["max_attempts"] < 1:
            raise serializers.ValidationError({"max_attempts": "At least one attempt."})
        if attrs.get("duration_minutes") == 0:
            attrs["duration_minutes"] = None
        if attrs.get("questions_per_attempt") == 0:
            attrs["questions_per_attempt"] = None
        weight = attrs.get("weight_percent")
        if weight is not None and not (Decimal("0") <= weight <= Decimal("100")):
            raise serializers.ValidationError({"weight_percent": "Between 0 and 100."})
        pass_marks = attrs.get("pass_marks")
        if pass_marks is not None and pass_marks < 0:
            raise serializers.ValidationError({"pass_marks": "Cannot be negative."})
        return attrs


class ExamDetailSerializer(ExamSerializer):
    sections = ExamSectionSerializer(many=True, read_only=True)
    questions = QuestionSerializer(many=True, read_only=True)

    class Meta(ExamSerializer.Meta):
        fields = ExamSerializer.Meta.fields + ["sections", "questions"]


# ---------------------------------------------------------------------------
# Student view (no answer keys)
# ---------------------------------------------------------------------------

PUBLIC_CONFIG_KEYS = {"min", "max", "min_label", "max_label", "max_files", "allowed_types", "placeholder"}


def public_question(question, option_order=None, include_key=False):
    options = list(question.options.all())
    if option_order:
        rank = {oid: i for i, oid in enumerate(option_order)}
        options.sort(key=lambda o: rank.get(o.pk, 10_000))
    data = {
        "id": question.pk,
        "section": question.section_id,
        "type": question.type,
        "prompt": question.prompt,
        "help_text": question.help_text,
        "required": question.required,
        "marks": str(services.question_max(question)),
        "negative_marks": str(question.negative_marks),
        "config": {k: v for k, v in (question.config or {}).items() if k in PUBLIC_CONFIG_KEYS},
        "options": [{"id": o.pk, "text": o.text} for o in options],
    }
    if include_key:
        for o, out in zip(options, data["options"]):
            out["is_correct"] = o.is_correct
        data["explanation"] = question.explanation
        cfg = question.config or {}
        if question.type == Question.SHORT:
            data["accepted_answers"] = cfg.get("accepted_answers") or []
        if question.type == Question.SCALE:
            data["correct_value"] = cfg.get("correct_value")
    return data


def answer_payload(answer, include_marks=False):
    data = {
        "id": answer.pk,
        "question": answer.question_id,
        "selected_options": [o.pk for o in answer.selected_options.all()],
        "text_answer": answer.text_answer,
        "scale_value": answer.scale_value,
        "attachment_ids": answer.attachment_ids or [],
        "flagged": answer.flagged,
        "saved_at": answer.saved_at,
    }
    if include_marks:
        data.update({
            "marks_awarded": answer.marks_awarded,
            "is_correct": answer.is_correct,
            "needs_review": answer.needs_review,
            "feedback": answer.feedback,
        })
    return data


def attachment_info(ids):
    if not ids:
        return {}
    return {
        f.pk: {"id": f.pk, "name": f.original_filename, "size": f.size_bytes, "mime_type": f.mime_type}
        for f in FileUpload.objects.filter(pk__in=ids)
    }


class AnswerInputSerializer(serializers.Serializer):
    question = serializers.IntegerField()
    selected_options = serializers.ListField(child=serializers.IntegerField(), required=False)
    text_answer = serializers.CharField(required=False, allow_blank=True, max_length=20000)
    scale_value = serializers.IntegerField(required=False, allow_null=True)
    attachment_ids = serializers.ListField(child=serializers.IntegerField(), required=False, max_length=10)
    flagged = serializers.BooleanField(required=False)


class AnswersInputSerializer(serializers.Serializer):
    answers = AnswerInputSerializer(many=True)


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

class StudentMiniSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    full_name = serializers.CharField()
    username = serializers.CharField()
    email = serializers.EmailField(allow_null=True, required=False)


class AttemptListSerializer(serializers.ModelSerializer):
    student = StudentMiniSerializer(read_only=True)
    exam_title = serializers.CharField(source="exam.title", read_only=True)
    time_taken_seconds = serializers.SerializerMethodField()
    percent = serializers.FloatField(read_only=True)
    ungraded_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = ExamAttempt
        fields = [
            "id", "exam", "exam_title", "student", "attempt_number", "status", "started_at",
            "deadline_at", "submitted_at", "auto_submitted", "time_taken_seconds", "auto_score",
            "manual_score", "score", "max_score", "percent", "needs_review", "ungraded_count",
            "graded_at",
        ]

    def get_time_taken_seconds(self, obj):
        if not obj.submitted_at:
            return None
        return max(int((obj.submitted_at - obj.started_at).total_seconds()), 0)


class GradeAnswerSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    marks_awarded = serializers.DecimalField(max_digits=6, decimal_places=2, allow_null=True)
    feedback = serializers.CharField(required=False, allow_blank=True, max_length=5000)


class GradeSerializer(serializers.Serializer):
    answers = GradeAnswerSerializer(many=True, required=False)
    feedback = serializers.CharField(required=False, allow_blank=True, max_length=5000)

