from django.utils.timezone import now
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.viewsets import ModelViewSet
from rest_framework.filters import SearchFilter, OrderingFilter
from rest_framework import generics, serializers as drf_serializers, status
from rest_framework.response import Response

from academics.models import AcademicTerm, Course, CourseOffering, CourseEnrollment, WeeklyRoutine, RoutineSlot, \
    ClassSession, Attendance, Assignment, AssignmentSubmission, Assessment, AssessmentResult, CourseResult
from accounts.permissions import HasPermissionCode
from academics.permissions import IsCourseOfferingInstructor
from .serializers import AcademicTermSerializer, CourseSerializer, CourseOfferingSerializer, \
    CourseEnrollmentSerializer, WeeklyRoutineSerializer, RoutineSlotSerializer, GenerateSessionsSerializer, \
    ClassSessionSerializer, AttendanceSerializer, AssignmentSerializer, AssignmentSubmissionSerializer, \
    AssessmentSerializer, AssessmentResultSerializer, CourseResultSerializer
from .services import AcademicTermService, RoutineSessionGenerator


# ─────────────────────────────────────────────────────────────────────────────
# Student: My Enrolled Courses
# ─────────────────────────────────────────────────────────────────────────────

class _InlineCourseSerializer(drf_serializers.ModelSerializer):
    """Minimal course data embedded in the enrolled-courses response."""
    class Meta:
        model = Course
        fields = [
            "id", "code", "title", "description",
            "thumbnail_url", "level", "category",
            "is_active", "is_published", "order",
        ]


class _InlineOfferingSerializer(drf_serializers.ModelSerializer):
    """Minimal offering data embedded in the enrolled-courses response."""
    course = _InlineCourseSerializer(read_only=True)

    class Meta:
        model = CourseOffering
        fields = [
            "id", "course", "academic_term",
            "section_code", "mode", "start_date", "end_date", "status",
        ]


class _MyEnrolledCourseSerializer(drf_serializers.ModelSerializer):
    """Serializer for the my-courses endpoint. Returns enrollment + nested offering + course."""
    course_offering = _InlineOfferingSerializer(read_only=True)

    class Meta:
        model = CourseEnrollment
        fields = [
            "id",
            "course_offering",
            "enrollment_date",
            "status",
            "enrollment_source",
            "remarks",
            "created_at",
        ]


class MyEnrolledCoursesView(generics.ListAPIView):
    """
    GET /api/academics/my-courses/

    Returns all course enrollments for the authenticated student.

    Query params:
      - status (optional): Filter by enrollment status.
        Values: active | pending | completed | dropped | failed
        Default: returns only `active` enrollments.
    """
    serializer_class = _MyEnrolledCourseSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        status_filter = self.request.query_params.get("status", "active")
        qs = CourseEnrollment.objects.filter(
            student=user,
        ).select_related(
            "course_offering",
            "course_offering__course",
            "course_offering__academic_term",
        )
        if status_filter and status_filter.lower() not in ["all", "any", ""]:
            qs = qs.filter(status=status_filter.lower())
        return qs.order_by("-created_at")


class AcademicTermViewSet(ModelViewSet):
    serializer_class = AcademicTermSerializer
    filter_backends = [SearchFilter, OrderingFilter]

    search_fields = ["name"]
    ordering_fields = ["start_date", "end_date", "created_at"]
    ordering = ["-start_date"]

    required_permissions = {
        "GET": "ACADEMIC_TERM_VIEW",
        "POST": "ACADEMIC_TERM_MANAGE",
        "PUT": "ACADEMIC_TERM_MANAGE",
        "PATCH": "ACADEMIC_TERM_MANAGE",
        "DELETE": "ACADEMIC_TERM_MANAGE",
    }
    permission_classes = [IsAuthenticated, HasPermissionCode]

    def get_queryset(self):
        user = self.request.user

        # superusers see all
        if user.is_superuser:
            return AcademicTerm.objects.all()

        # institution-scoped
        return AcademicTerm.objects.filter(
            institution=user.institution
        )

    def perform_create(self, serializer):
        term = serializer.save(
            created_by=self.request.user,
            updated_by=self.request.user
        )

        if term.is_current:
            AcademicTermService.set_current_term(term)

    def perform_update(self, serializer):
        term = serializer.save(updated_by=self.request.user)

        if term.is_current:
            AcademicTermService.set_current_term(term)


class CourseViewSet(ModelViewSet):
    serializer_class = CourseSerializer
    filter_backends = [SearchFilter, OrderingFilter]

    search_fields = ["code", "title"]
    ordering_fields = ["title", "created_at"]
    ordering = ["title"]

    required_permissions = {
        "GET": "COURSES_VIEW",
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }
    permission_classes = [IsAuthenticated, HasPermissionCode]

    def get_permissions(self):
        if self.action in ["list", "retrieve"]:
            return [AllowAny()]
        return [permission() for permission in self.permission_classes]

    def get_queryset(self):
        user = self.request.user
        if user.is_superuser:
            return Course.objects.all()

        return Course.objects.filter(
            institution=user.institution
        )

    def perform_create(self, serializer):
        serializer.save(
            created_by=self.request.user,
            updated_by=self.request.user
        )

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)


class CourseOfferingViewSet(ModelViewSet):
    serializer_class = CourseOfferingSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permission = "COURSES_OFFER"

    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["course__title", "course__code", "section_code"]
    ordering_fields = ["created_at", "start_date"]
    ordering = ["-created_at"]

    def get_course_offering_for_object(self, obj):
        return obj

    def get_queryset(self):
        user = self.request.user

        if user.is_superuser:
            return CourseOffering.objects.select_related(
                "course", "academic_term"
            )

        return CourseOffering.objects.filter(
            institution=user.institution
        ).select_related("course", "academic_term")

    def perform_create(self, serializer):
        serializer.save(
            institution=self.request.user.institution,
            created_by=self.request.user,
            updated_by=self.request.user
        )

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)


class CourseEnrollmentViewSet(ModelViewSet):
    serializer_class = CourseEnrollmentSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode]

    required_permissions = {
        "GET": "COURSES_VIEW",
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = [
        "student__full_name",
        "student__username",
        "course_offering__course__title",
        "course_offering__course__code",
    ]
    ordering_fields = ["created_at", "enrollment_date"]
    ordering = ["-created_at"]

    def get_queryset(self):
        user = self.request.user

         # Superuser → everything
        if user.is_superuser:
            return CourseEnrollment.objects.select_related(
                "student",
                "course_offering",
                "course_offering__course",
                "course_offering__academic_term",
            )

        # student → only own enrollments
        if user.has_role_code("student"):
            return CourseEnrollment.objects.filter(
                student=user
            ).select_related(
                "course_offering",
                "course_offering__course",
                "course_offering__academic_term",
            )

        # Admin / coordinator / others → institution scope
        return CourseEnrollment.objects.filter(
            course_offering__institution=user.institution
        ).select_related(
            "student",
            "course_offering",
            "course_offering__course",
            "course_offering__academic_term",
        )

    def perform_create(self, serializer):
        serializer.save(
            created_by=self.request.user,
            updated_by=self.request.user,
            enrollment_source="admin"
        )

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

class WeeklyRoutineViewSet(ModelViewSet):
    """
    A single standard weekly class routine per academic term.

    Extra actions:
      POST /weekly-routines/{id}/generate-sessions/
        Generates `ClassSession` rows for the routine (or a specific
        part of it) over a date range.
        Body (all optional): start_date, end_date, slot_ids,
        course_offering_ids, weekdays, overwrite.
    """
    serializer_class = WeeklyRoutineSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode]

    required_permissions = {
        "GET": "COURSES_VIEW",
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [OrderingFilter]
    ordering_fields = ["academic_term__start_date", "created_at"]
    ordering = ["-academic_term__start_date"]

    def get_queryset(self):
        user = self.request.user
        qs = WeeklyRoutine.objects.select_related("academic_term").prefetch_related(
            "slots", "slots__course_offering", "slots__course_offering__course"
        )

        if user.is_superuser:
            return qs

        if user.has_role_code("student"):
            return qs.filter(
                slots__course_offering__enrollments__student=user
            ).distinct()

        return qs.filter(academic_term__institution=user.institution)

    def perform_create(self, serializer):
        serializer.save(
            created_by=self.request.user,
            updated_by=self.request.user
        )

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

    @action(detail=True, methods=["post"], url_path="generate-sessions")
    def generate_sessions(self, request, pk=None):
        weekly_routine = self.get_object()

        params = GenerateSessionsSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        data = params.validated_data

        result = RoutineSessionGenerator.generate_for_routine(
            weekly_routine,
            start_date=data.get("start_date"),
            end_date=data.get("end_date"),
            slot_ids=data.get("slot_ids"),
            course_offering_ids=data.get("course_offering_ids"),
            weekdays=data.get("weekdays"),
            overwrite=data.get("overwrite", False),
        )

        return Response({
            "created_count": len(result["created"]),
            "updated_count": len(result["updated"]),
            "skipped_count": len(result["skipped"]),
            "created": ClassSessionSerializer(result["created"], many=True).data,
        }, status=status.HTTP_200_OK)


class RoutineSlotViewSet(ModelViewSet):
    """
    A single recurring weekday/time slot within a WeeklyRoutine.

    Extra actions:
      POST /routine-slots/{id}/generate-sessions/
        Generates `ClassSession` rows for just this one slot over a
        date range - use this to generate a specific part of the
        routine instead of the whole term.
    """
    serializer_class = RoutineSlotSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permissions = {
        "GET": "COURSES_VIEW",
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [OrderingFilter]
    ordering_fields = ["weekday", "start_time"]
    ordering = ["weekday", "start_time"]

    def get_course_offering_id_for_create(self, request):
        return request.data.get("course_offering")

    def get_queryset(self):
        user = self.request.user
        qs = RoutineSlot.objects.select_related(
            "course_offering", "course_offering__course", "weekly_routine"
        )

        weekly_routine_id = self.request.query_params.get("weekly_routine")
        if weekly_routine_id:
            qs = qs.filter(weekly_routine_id=weekly_routine_id)

        if user.is_superuser:
            return qs

        if user.has_role_code("student"):
            return qs.filter(
                course_offering__enrollments__student=user
            ).distinct()

        return qs.filter(
            course_offering__institution=user.institution
        )

    @action(detail=True, methods=["post"], url_path="generate-sessions")
    def generate_sessions(self, request, pk=None):
        slot = self.get_object()

        params = GenerateSessionsSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        data = params.validated_data

        result = RoutineSessionGenerator.generate_for_slot(
            slot,
            start_date=data.get("start_date"),
            end_date=data.get("end_date"),
            overwrite=data.get("overwrite", False),
        )

        return Response({
            "created_count": len(result["created"]),
            "updated_count": len(result["updated"]),
            "skipped_count": len(result["skipped"]),
            "created": ClassSessionSerializer(result["created"], many=True).data,
        }, status=status.HTTP_200_OK)


class ClassSessionViewSet(ModelViewSet):
    serializer_class = ClassSessionSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permissions = {
        "GET": "COURSES_VIEW",
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [OrderingFilter]
    ordering_fields = ["session_date"]
    ordering = ["-session_date"]

    def get_course_offering_id_for_create(self, request):
        return request.data.get("course_offering")

    def get_queryset(self):
        user = self.request.user

        if user.is_superuser:
            return ClassSession.objects.select_related(
                "course_offering"
            )

        # Students → only their sessions
        if user.has_role_code("student"):
            return ClassSession.objects.filter(
                course_offering__enrollments__student=user
            ).distinct()

        return ClassSession.objects.filter(
            course_offering__institution=user.institution
        ).select_related("course_offering")


class AttendanceViewSet(ModelViewSet):
    serializer_class = AttendanceSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permissions = {
        "GET": "COURSES_VIEW",
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["student__full_name", "student__username"]
    ordering_fields = ["created_at"]
    ordering = ["student__full_name"]

    def get_course_offering_for_object(self, obj):
        return obj.class_session.course_offering

    def get_course_offering_id_for_create(self, request):
        class_session_id = request.data.get("class_session")
        if not class_session_id:
            return None

        return ClassSession.objects.filter(
            pk=class_session_id
        ).values_list("course_offering_id", flat=True).first()

    def get_queryset(self):
        user = self.request.user

        # Superuser → everything
        if user.is_superuser:
            return Attendance.objects.select_related(
                "student",
                "class_session",
                "class_session__course_offering",
            )

        # Student → only own attendance
        if user.has_role_code("student"):
            return Attendance.objects.filter(
                student=user
            ).select_related(
                "class_session",
                "class_session__course_offering",
            )

        # Admin / teacher → institution scope
        return Attendance.objects.filter(
            class_session__course_offering__institution=user.institution
        ).select_related(
            "student",
            "class_session",
            "class_session__course_offering",
        )

    def perform_create(self, serializer):
        serializer.save(
            marked_by=self.request.user
        )

    def perform_update(self, serializer):
        serializer.save(
            marked_by=self.request.user
        )


class AssignmentViewSet(ModelViewSet):
    serializer_class = AssignmentSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permissions = {
        "GET": "COURSES_VIEW",
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["title"]
    ordering_fields = ["due_at", "created_at"]
    ordering = ["-due_at"]

    def get_course_offering_id_for_create(self, request):
        return request.data.get("course_offering")

    def get_queryset(self):
        user = self.request.user

        if user.is_superuser:
            return Assignment.objects.select_related("course_offering")

        if user.has_role_code("student"):
            return Assignment.objects.filter(
                course_offering__enrollments__student=user
            ).distinct()

        return Assignment.objects.filter(
            course_offering__institution=user.institution
        )

    def perform_create(self, serializer):
        serializer.save(
            created_by=self.request.user,
            updated_by=self.request.user
        )

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)


class AssignmentSubmissionViewSet(ModelViewSet):
    serializer_class = AssignmentSubmissionSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permissions = {
        "GET": "COURSES_VIEW",
        "POST": "COURSES_VIEW",     # students submit
        "PUT": "COURSES_MANAGE",    # grading
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["student__full_name"]
    ordering_fields = ["submitted_at"]
    ordering = ["-submitted_at"]

    def get_course_offering_for_object(self, obj):
        return obj.assignment.course_offering

    def get_queryset(self):
        user = self.request.user

        if user.is_superuser:
            return AssignmentSubmission.objects.select_related(
                "student", "assignment"
            )

        if user.has_role_code("student"):
            return AssignmentSubmission.objects.filter(
                student=user
            ).select_related("assignment")

        return AssignmentSubmission.objects.filter(
            assignment__course_offering__institution=user.institution
        )

    def perform_create(self, serializer):
        serializer.save(student=self.request.user)

    def perform_update(self, serializer):
        serializer.save(
            graded_by=self.request.user,
            graded_at=now()
        )


class AssessmentViewSet(ModelViewSet):
    serializer_class = AssessmentSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permissions = {
        "GET": "COURSES_VIEW",
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    def get_course_offering_id_for_create(self, request):
        return request.data.get("course_offering")

    def get_queryset(self):
        user = self.request.user

        if user.is_superuser:
            return Assessment.objects.all()

        if user.has_role_code("student"):
            return Assessment.objects.filter(
                course_offering__enrollments__student=user
            ).distinct()

        return Assessment.objects.filter(
            course_offering__institution=user.institution
        )


class AssessmentResultViewSet(ModelViewSet):
    serializer_class = AssessmentResultSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permissions = {
        "GET": "COURSES_VIEW",
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    def get_course_offering_for_object(self, obj):
        return obj.assessment.course_offering

    def get_course_offering_id_for_create(self, request):
        assessment_id = request.data.get("assessment")
        if not assessment_id:
            return None

        return Assessment.objects.filter(
            pk=assessment_id
        ).values_list("course_offering_id", flat=True).first()

    def get_queryset(self):
        user = self.request.user

        if user.is_superuser:
            return AssessmentResult.objects.select_related(
                "assessment", "enrollment"
            )

        if user.has_role_code("student"):
            return AssessmentResult.objects.filter(
                enrollment__student=user
            )

        return AssessmentResult.objects.filter(
            enrollment__course_offering__institution=user.institution
        )


class CourseResultViewSet(ModelViewSet):
    serializer_class = CourseResultSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode]

    required_permissions = {
        "GET": "COURSES_VIEW",
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    def get_queryset(self):
        user = self.request.user

        if user.is_superuser:
            return CourseResult.objects.all()

        if user.has_role_code("student"):
            return CourseResult.objects.filter(
                enrollment__student=user
            )

        return CourseResult.objects.filter(
            enrollment__course_offering__institution=user.institution
        )
