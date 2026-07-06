from django.utils.timezone import now
from rest_framework import serializers
from academics.models import AcademicTerm, Course, CourseInstructor, CourseOffering, CourseEnrollment, \
    WeeklyRoutine, RoutineSlot, ClassSession, Attendance, Assignment, AssignmentSubmission, Assessment, \
    AssessmentResult, CourseResult
from accounts.models import User
from files.models import FileUpload


class UserMinimalSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "username", "full_name", "email", "profile_photo"]


class AcademicTermSerializer(serializers.ModelSerializer):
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


class CourseSerializer(serializers.ModelSerializer):
    instructors_details = UserMinimalSerializer(source='instructors', many=True, read_only=True)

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


class CourseInstructorSerializer(serializers.ModelSerializer):
    user_id = serializers.IntegerField(source="user.id", read_only=True)
    name = serializers.CharField(source="user.full_name", read_only=True)
    profile_picture = serializers.CharField(source="user.profile_photo", read_only=True)

    class Meta:
        model = CourseInstructor
        fields = ["id", "user", "user_id", "name", "profile_picture", "role"]
        read_only_fields = ("user_id", "name", "profile_picture")


class CourseOfferingSerializer(serializers.ModelSerializer):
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

    def get_is_instructor(self, obj):
        request = self.context.get("request")
        user = getattr(request, "user", None)

        if not user or not user.is_authenticated:
            return False

        return obj.instructors.filter(user=user).exists()

    def validate(self, attrs):
        start = attrs.get("start_date")
        end = attrs.get("end_date")

        if start and end and start > end:
            raise serializers.ValidationError(
                "End date must be after start date."
            )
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


class CourseEnrollmentSerializer(serializers.ModelSerializer):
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

    def validate(self, attrs):
        course_offering = attrs.get("course_offering")
        student = attrs.get("student")

        if not course_offering:
            return attrs

        # Capacity check
        if course_offering.max_students:
            active_count = course_offering.enrollments.filter(
                status__in=["pending", "active"]
            ).count()

            if active_count >= course_offering.max_students:
                raise serializers.ValidationError(
                    "This course offering has reached maximum capacity."
                )

        return attrs


class RoutineSlotSerializer(serializers.ModelSerializer):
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


class WeeklyRoutineSerializer(serializers.ModelSerializer):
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


class ClassSessionSerializer(serializers.ModelSerializer):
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

    def validate(self, attrs):
        start = attrs.get("start_time")
        end = attrs.get("end_time")

        if start and end and start >= end:
            raise serializers.ValidationError(
                "End time must be after start time."
            )
        return attrs


class AttendanceSerializer(serializers.ModelSerializer):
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


class AssignmentSerializer(serializers.ModelSerializer):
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

    def validate(self, attrs):
        if (
            attrs.get("allow_late_submission") is False
            and attrs.get("late_penalty_percent")
        ):
            raise serializers.ValidationError(
                "Late penalty is not applicable if late submission is disabled."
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
            "url": obj.attachment.url,
            "mime_type": obj.attachment.mime_type,
        }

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


class AssessmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Assessment
        fields = "__all__"
        read_only_fields = ("created_at", "updated_at")


class AssessmentResultSerializer(serializers.ModelSerializer):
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
        read_only_fields = ("created_at",)


class CourseResultSerializer(serializers.ModelSerializer):
    class Meta:
        model = CourseResult
        fields = "__all__"