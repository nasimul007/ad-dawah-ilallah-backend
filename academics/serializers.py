from decimal import Decimal

from django.db import transaction
from django.utils.timezone import now
from rest_framework import serializers
from academics.models import AcademicTerm, Course, CourseInstructor, CourseOffering, CourseEnrollment, \
    WeeklyRoutine, RoutineSlot, ClassSession, Attendance, Assignment, AssignmentSubmission, Assessment, \
    AssessmentResult, CourseResult
from accounts.models import User
from accounts.scoping import is_platform_admin, same_institution
from files.models import FileUpload
from files.urls_helpers import file_download_url


class InstitutionScopedMixin:
    """
    Keeps every write inside the caller's institution.

    - A serializer with an `institution` field gets it as read-only for
      everyone except platform admins; the view fills it from the caller.
    - `_ensure_same_institution()` rejects references (course, term,
      offering, student ...) that live in another institution.
    """

    def _caller(self):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        return user

    def _lock_institution_field(self):
        caller = self._caller()
        if "institution" in self.fields and not is_platform_admin(caller):
            self.fields["institution"].read_only = True
            self.fields["institution"].required = False

    def _ensure_same_institution(self, institution_id, field):
        caller = self._caller()
        if caller is None:
            return
        if not same_institution(caller, institution_id):
            raise serializers.ValidationError(
                {field: "This object belongs to another institution."}
            )

    def _ensure_user_in_institution(self, user, institution_id, field):
        """A user reference must be in the same institution (or unassigned)."""
        if user is None or is_platform_admin(self._caller()):
            return
        if user.institution_id not in (None, institution_id):
            raise serializers.ValidationError(
                {field: "This user belongs to another institution."}
            )


class UserMinimalSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "username", "full_name", "email", "profile_photo"]


class AcademicTermSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock_institution_field()

    class Meta:
        model = AcademicTerm
        fields = [
            "id",
            "institution",
            "name",
            "start_date",
            "end_date",
            "is_current",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ("created_at", "updated_at")

    def validate(self, attrs):
        start = attrs.get("start_date")
        end = attrs.get("end_date")

        if start and end and start >= end:
            raise serializers.ValidationError(
                "End date must be after start date."
            )

        return attrs


class CourseSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    instructors_details = UserMinimalSerializer(source='instructors', many=True, read_only=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock_institution_field()

    class Meta:
        model = Course
        fields = [
            "id",
            "institution",
            "code",
            "title",
            "description",
            "level",
            "category",
            "credit_hours",
            "default_duration_weeks",
            "instructors",
            "instructors_details",
            "thumbnail_url",
            "is_active",
            "is_published",
            "order",
            "syllabus",
            "outline",
            "roadmap",
            "payment_details",
            "class_routine_text",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ("created_at", "updated_at", "instructors_details")

    def validate_code(self, value):
        return value.upper()

    def validate(self, attrs):
        caller = self._caller()
        institution = attrs.get("institution") or getattr(self.instance, "institution", None)
        institution_id = institution.pk if institution else getattr(caller, "institution_id", None)
        for instructor in attrs.get("instructors", []) or []:
            self._ensure_user_in_institution(instructor, institution_id, "instructors")
        return attrs


class CourseInstructorSerializer(serializers.ModelSerializer):
    user_id = serializers.IntegerField(source="user.id", read_only=True)
    name = serializers.CharField(source="user.full_name", read_only=True)
    profile_picture = serializers.CharField(source="user.profile_photo", read_only=True)

    class Meta:
        model = CourseInstructor
        fields = ["id", "user", "user_id", "name", "profile_picture", "role"]
        read_only_fields = ("user_id", "name", "profile_picture")


class CourseOfferingSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    instructors = CourseInstructorSerializer(many=True, required=False)
    course_name = serializers.CharField(source="course.title", read_only=True)
    academic_term_name = serializers.CharField(source="academic_term.name", read_only=True)
    is_instructor = serializers.SerializerMethodField()

    class Meta:
        model = CourseOffering
        fields = [
            "id",
            "institution",
            "course",
            "academic_term",
            "section_code",
            "mode",
            "max_students",
            "start_date",
            "end_date",
            "coordinator",
            "primary_educator",
            "status",
            "course_name",
            "academic_term_name",
            "instructors",
            "is_instructor",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ("created_at", "updated_at", "is_instructor")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock_institution_field()

    def get_is_instructor(self, obj):
        request = self.context.get("request")
        user = getattr(request, "user", None)

        if not user or not user.is_authenticated:
            return False

        # Uses the prefetched `instructors` relation - no query per row.
        return any(ci.user_id == user.pk for ci in obj.instructors.all())

    def validate(self, attrs):
        start = attrs.get("start_date")
        end = attrs.get("end_date")

        if start and end and start > end:
            raise serializers.ValidationError(
                "End date must be after start date."
            )

        caller = self._caller()
        institution = attrs.get("institution") or getattr(self.instance, "institution", None)
        institution_id = institution.pk if institution else getattr(caller, "institution_id", None)

        course = attrs.get("course")
        if course is not None:
            self._ensure_same_institution(course.institution_id, "course")
            if course.institution_id != institution_id and institution_id is not None:
                raise serializers.ValidationError({"course": "Course is not in this offering's institution."})

        term = attrs.get("academic_term")
        if term is not None:
            self._ensure_same_institution(term.institution_id, "academic_term")
            if term.institution_id != institution_id and institution_id is not None:
                raise serializers.ValidationError({"academic_term": "Term is not in this offering's institution."})

        for field in ("coordinator", "primary_educator"):
            self._ensure_user_in_institution(attrs.get(field), institution_id, field)
        for instructor in attrs.get("instructors", []) or []:
            self._ensure_user_in_institution(instructor.get("user"), institution_id, "instructors")
        return attrs

    def create(self, validated_data):
        instructors_data = validated_data.pop("instructors", [])
        offering = CourseOffering.objects.create(**validated_data)

        for instructor in instructors_data:
            CourseInstructor.objects.create(
                course_offering=offering,
                **instructor
            )

        return offering

    def update(self, instance, validated_data):
        instructors_data = validated_data.pop("instructors", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()

        if instructors_data is not None:
            instance.instructors.all().delete()
            for instructor in instructors_data:
                CourseInstructor.objects.create(
                    course_offering=instance,
                    **instructor
                )

        return instance


class CourseEnrollmentSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    class Meta:
        model = CourseEnrollment
        fields = [
            "id",
            "course_offering",
            "student",
            "enrollment_date",
            "status",
            "enrollment_source",
            "remarks",
            "created_at",
            "updated_at",
        ]
        read_only_fields = (
            "enrollment_date",
            "created_at",
            "updated_at",
        )

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation["student"] = UserMinimalSerializer(instance.student).data
        return representation

    SEAT_STATUSES = ("pending", "active")

    def validate(self, attrs):
        course_offering = attrs.get("course_offering") or getattr(self.instance, "course_offering", None)
        student = attrs.get("student") or getattr(self.instance, "student", None)

        if course_offering is not None:
            self._ensure_same_institution(course_offering.institution_id, "course_offering")
            self._ensure_user_in_institution(student, course_offering.institution_id, "student")

        return attrs

    def _check_capacity(self, offering_id, status_value, exclude_pk=None):
        """
        Seat check run inside the write transaction with the offering row
        locked, so two concurrent enrollments can't both take the last seat.
        """
        if status_value not in self.SEAT_STATUSES:
            return
        offering = CourseOffering.objects.select_for_update().get(pk=offering_id)
        if not offering.max_students:
            return
        taken = offering.enrollments.filter(status__in=self.SEAT_STATUSES)
        if exclude_pk is not None:
            taken = taken.exclude(pk=exclude_pk)
        if taken.count() >= offering.max_students:
            raise serializers.ValidationError(
                "This course offering has reached maximum capacity."
            )

    def create(self, validated_data):
        with transaction.atomic():
            self._check_capacity(
                validated_data["course_offering"].pk,
                validated_data.get("status", "pending"),
            )
            return super().create(validated_data)

    def update(self, instance, validated_data):
        with transaction.atomic():
            offering = validated_data.get("course_offering", instance.course_offering)
            new_status = validated_data.get("status", instance.status)
            takes_new_seat = (
                offering.pk != instance.course_offering_id
                or instance.status not in self.SEAT_STATUSES
            )
            if takes_new_seat:
                self._check_capacity(offering.pk, new_status, exclude_pk=instance.pk)
            return super().update(instance, validated_data)


class RoutineSlotSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    course_code = serializers.CharField(source="course_offering.course.code", read_only=True)
    course_title = serializers.CharField(source="course_offering.course.title", read_only=True)
    section_code = serializers.CharField(source="course_offering.section_code", read_only=True)
    weekday_display = serializers.CharField(source="get_weekday_display", read_only=True)

    class Meta:
        model = RoutineSlot
        fields = [
            "id",
            "weekly_routine",
            "course_offering",
            "course_code",
            "course_title",
            "section_code",
            "weekday",
            "weekday_display",
            "start_time",
            "end_time",
            "class_type",
            "location",
            "zoom_link",
            "youtube_link",
        ]

    def validate(self, attrs):
        weekly_routine = attrs.get("weekly_routine") or getattr(self.instance, "weekly_routine", None)
        course_offering = attrs.get("course_offering") or getattr(self.instance, "course_offering", None)
        weekday = attrs.get("weekday", getattr(self.instance, "weekday", None))
        start_time = attrs.get("start_time", getattr(self.instance, "start_time", None))
        end_time = attrs.get("end_time", getattr(self.instance, "end_time", None))
        location = attrs.get("location", getattr(self.instance, "location", None))

        if start_time and end_time and start_time >= end_time:
            raise serializers.ValidationError(
                "End time must be after start time."
            )

        if course_offering is not None:
            self._ensure_same_institution(course_offering.institution_id, "course_offering")
        if weekly_routine is not None:
            self._ensure_same_institution(weekly_routine.academic_term.institution_id, "weekly_routine")

        if weekly_routine and course_offering:
            if course_offering.academic_term_id != weekly_routine.academic_term_id:
                raise serializers.ValidationError(
                    "Course offering does not belong to this routine's academic term."
                )

        if weekly_routine and weekday is not None and start_time and end_time:
            overlapping = RoutineSlot.objects.filter(
                weekly_routine=weekly_routine,
                weekday=weekday,
                start_time__lt=end_time,
                end_time__gt=start_time,
            )
            if self.instance:
                overlapping = overlapping.exclude(pk=self.instance.pk)

            if overlapping.filter(course_offering=course_offering).exists():
                raise serializers.ValidationError(
                    "This course offering already has an overlapping slot on this weekday."
                )

            if location and overlapping.filter(location=location).exists():
                raise serializers.ValidationError(
                    f"Location '{location}' is already booked for an overlapping time on this weekday."
                )

        return attrs


class WeeklyRoutineSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    academic_term_name = serializers.CharField(source="academic_term.name", read_only=True)
    slots = RoutineSlotSerializer(many=True, read_only=True)
    slots_count = serializers.IntegerField(source="slots.count", read_only=True)

    class Meta:
        model = WeeklyRoutine
        fields = [
            "id",
            "academic_term",
            "academic_term_name",
            "name",
            "is_published",
            "slots",
            "slots_count",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ("created_at", "updated_at")

    def validate_academic_term(self, term):
        self._ensure_same_institution(term.institution_id, "academic_term")
        return term


class GenerateSessionsSerializer(serializers.Serializer):
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False)
    slot_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True
    )
    course_offering_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True
    )
    weekdays = serializers.ListField(
        child=serializers.IntegerField(min_value=0, max_value=6), required=False, allow_empty=True
    )
    overwrite = serializers.BooleanField(default=False, required=False)

    def validate(self, attrs):
        start = attrs.get("start_date")
        end = attrs.get("end_date")

        if start and end and start > end:
            raise serializers.ValidationError(
                "End date must be after start date."
            )
        return attrs


class ClassSessionSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    class Meta:
        model = ClassSession
        fields = [
            "id",
            "course_offering",
            "routine_slot",
            "session_date",
            "start_time",
            "end_time",
            "topic",
            "class_type",
            "recording_url",
            "notes",
        ]
        read_only_fields = ("routine_slot",)

    def validate_course_offering(self, offering):
        self._ensure_same_institution(offering.institution_id, "course_offering")
        return offering

    def validate(self, attrs):
        start = attrs.get("start_time")
        end = attrs.get("end_time")

        if start and end and start >= end:
            raise serializers.ValidationError(
                "End time must be after start time."
            )
        return attrs


class AttendanceSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    class Meta:
        model = Attendance
        fields = [
            "id",
            "class_session",
            "student",
            "status",
            "check_in_time",
            "remarks",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ("created_at", "updated_at")

    def validate(self, attrs):
        class_session = attrs.get("class_session")
        student = attrs.get("student")

        if not class_session or not student:
            return attrs

        self._ensure_same_institution(class_session.course_offering.institution_id, "class_session")

        # Ensure student is enrolled in this course offering
        is_enrolled = CourseEnrollment.objects.filter(
            course_offering=class_session.course_offering,
            student=student,
            status__in=["pending", "active", "completed"]
        ).exists()

        if not is_enrolled:
            raise serializers.ValidationError(
                "Student is not enrolled in this course offering."
            )

        return attrs


class AssignmentSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    class Meta:
        model = Assignment
        fields = [
            "id",
            "course_offering",
            "title",
            "description",
            "type",
            "max_marks",
            "due_at",
            "allow_late_submission",
            "late_penalty_percent",
            "instruction_file",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ("created_at", "updated_at")

    def validate_course_offering(self, offering):
        self._ensure_same_institution(offering.institution_id, "course_offering")
        return offering

    def validate_late_penalty_percent(self, value):
        if value is not None and not (0 <= value <= 100):
            raise serializers.ValidationError("Late penalty must be between 0 and 100.")
        return value

    def validate(self, attrs):
        if (
            attrs.get("allow_late_submission") is False
            and attrs.get("late_penalty_percent")
        ):
            raise serializers.ValidationError(
                "Late penalty is not applicable if late submission is disabled."
            )

        instruction_file = attrs.get("instruction_file")
        if instruction_file is not None:
            caller = self._caller()
            if (
                instruction_file.used_for != "assignment_instruction"
                or instruction_file.status != FileUpload.STATUS_UPLOADED
                or (caller is not None and instruction_file.owner_id != caller.pk)
            ):
                raise serializers.ValidationError(
                    {"instruction_file": "This file was not uploaded as an assignment instruction by you."}
                )
        return attrs


class AssignmentSubmissionSerializer(serializers.ModelSerializer):
    # Write-only: id of a `FileUpload` created via the /api/files/ presigned
    # upload flow (used_for="assignment_submission"). Replaces `attachment`
    # on save once ownership/entity checks pass.
    attachment_file_id = serializers.PrimaryKeyRelatedField(
        queryset=FileUpload.objects.all(),
        write_only=True,
        required=False,
        source="attachment",
    )
    attachment_details = serializers.SerializerMethodField()
    is_late = serializers.SerializerMethodField()
    final_marks = serializers.SerializerMethodField()
    revision = serializers.SerializerMethodField()

    class Meta:
        model = AssignmentSubmission
        fields = [
            "id",
            "assignment",
            "student",
            "submitted_at",
            "text_answer",
            "attachment",
            "attachment_file_id",
            "attachment_details",
            "marks_obtained",
            "feedback",
            "graded_by",
            "graded_at",
            "is_late",
            "final_marks",
            "revision",
        ]
        read_only_fields = (
            "student",
            "submitted_at",
            "attachment",
            "graded_by",
            "graded_at",
        )

    def get_attachment_details(self, obj):
        if not obj.attachment:
            return None
        return {
            "id": obj.attachment.id,
            "original_filename": obj.attachment.original_filename,
            # Access-checked download endpoint that redirects to a short-lived
            # presigned URL (see files.views.FileDownloadView).
            "url": file_download_url(self.context.get("request"), obj.attachment.id),
            "mime_type": obj.attachment.mime_type,
        }

    def get_revision(self, obj):
        """Open/closed "return for revision" request (gradebook.RevisionRequest)."""
        rev = getattr(obj, "revision_request", None)
        if rev is None:
            return None
        return {
            "note": rev.note,
            "requested_at": rev.requested_at,
            "resubmitted_at": rev.resubmitted_at,
            "open": rev.resubmitted_at is None,
        }

    def get_is_late(self, obj):
        return bool(obj.submitted_at and obj.assignment.due_at and obj.submitted_at > obj.assignment.due_at)

    def get_final_marks(self, obj):
        """Marks after the assignment's late penalty (raw marks are kept as entered)."""
        if obj.marks_obtained is None:
            return None
        penalty = obj.assignment.late_penalty_percent or Decimal("0")
        if self.get_is_late(obj) and penalty:
            return str((obj.marks_obtained * (Decimal("100") - penalty) / Decimal("100")).quantize(Decimal("0.01")))
        return str(obj.marks_obtained)

    def validate_marks_obtained(self, value):
        assignment = getattr(self.instance, "assignment", None)
        if value is not None:
            if value < 0:
                raise serializers.ValidationError("Marks cannot be negative.")
            if assignment is not None and value > assignment.max_marks:
                raise serializers.ValidationError(
                    f"Marks cannot exceed the assignment's maximum of {assignment.max_marks}."
                )
        return value

    def validate(self, attrs):
        # marks_obtained/feedback are only settable on update (instructor
        # grading, gated by COURSES_MANAGE at the view level) — never on the
        # student's initial create.
        if self.instance is None:
            attrs.pop("marks_obtained", None)
            attrs.pop("feedback", None)

        assignment = attrs.get("assignment") or getattr(self.instance, "assignment", None)

        request = self.context.get("request")
        student = getattr(self.instance, "student", None) or (
            request.user if request else None
        )

        # These checks only apply when creating (or changing the assignment on
        # update, which isn't actually allowed by read/write rules but is kept
        # defensive here).
        if assignment and student:
            is_enrolled = CourseEnrollment.objects.filter(
                course_offering=assignment.course_offering,
                student=student,
                status__in=["pending", "active", "completed"],
            ).exists()

            if not is_enrolled:
                raise serializers.ValidationError(
                    "Student is not enrolled in this course offering."
                )

            # Due date check
            if assignment.due_at < now() and not assignment.allow_late_submission:
                raise serializers.ValidationError(
                    "Assignment submission deadline has passed."
                )

        attachment = attrs.get("attachment")
        if attachment is not None and assignment is not None:
            if (
                attachment.used_for != "assignment_submission"
                or attachment.entity_id != assignment.id
                or attachment.status != FileUpload.STATUS_UPLOADED
                or (request and attachment.owner_id != request.user.id)
            ):
                raise serializers.ValidationError(
                    {"attachment_file_id": "This file was not uploaded for this assignment."}
                )

        return attrs


class AssessmentSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    class Meta:
        model = Assessment
        fields = "__all__"
        read_only_fields = ("created_at", "updated_at", "created_by", "updated_by")

    def validate_course_offering(self, offering):
        self._ensure_same_institution(offering.institution_id, "course_offering")
        return offering

    def validate_max_marks(self, value):
        if value <= 0:
            raise serializers.ValidationError("Max marks must be positive.")
        return value

    def validate_weight_percent(self, value):
        if value is not None and not (0 <= value <= 100):
            raise serializers.ValidationError("Weight must be between 0 and 100.")
        return value


class AssessmentResultSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    assessment_details = AssessmentSerializer(source="assessment", read_only=True)

    class Meta:
        model = AssessmentResult
        fields = [
            "id",
            "assessment",
            "assessment_details",
            "enrollment",
            "marks_obtained",
            "remarks",
            "graded_by",
            "created_at",
        ]
        read_only_fields = ("created_at", "graded_by")

    def validate(self, attrs):
        assessment = attrs.get("assessment") or getattr(self.instance, "assessment", None)
        enrollment = attrs.get("enrollment") or getattr(self.instance, "enrollment", None)
        marks = attrs.get("marks_obtained", getattr(self.instance, "marks_obtained", None))

        if assessment is not None:
            self._ensure_same_institution(assessment.course_offering.institution_id, "assessment")
        if assessment is not None and enrollment is not None:
            if enrollment.course_offering_id != assessment.course_offering_id:
                raise serializers.ValidationError(
                    {"enrollment": "This enrollment is not in the assessment's course offering."}
                )
        if assessment is not None and marks is not None:
            if marks < 0:
                raise serializers.ValidationError({"marks_obtained": "Marks cannot be negative."})
            if marks > assessment.max_marks:
                raise serializers.ValidationError(
                    {"marks_obtained": f"Marks cannot exceed the maximum of {assessment.max_marks}."}
                )
        return attrs


class CourseResultSerializer(InstitutionScopedMixin, serializers.ModelSerializer):
    class Meta:
        model = CourseResult
        fields = [
            "id",
            "enrollment",
            "total_marks",
            "grade",
            "grade_point",
            "result_status",
            "published_at",
            "remarks",
        ]

    def validate_enrollment(self, enrollment):
        self._ensure_same_institution(enrollment.course_offering.institution_id, "enrollment")
        return enrollment

    def validate_total_marks(self, value):
        if value < 0:
            raise serializers.ValidationError("Total marks cannot be negative.")
        return value

    def validate_grade_point(self, value):
        if value is not None and not (0 <= value <= 5):
            raise serializers.ValidationError("Grade point must be between 0 and 5.")
        return value