from django.utils.timezone import now
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.viewsets import ModelViewSet
from rest_framework.filters import SearchFilter, OrderingFilter
from rest_framework import generics, serializers as drf_serializers, status
from rest_framework.response import Response

from academics.models import AcademicTerm, Course, CourseOffering, CourseEnrollment, WeeklyRoutine, RoutineSlot, \
    ClassSession, Attendance, Assignment, AssignmentSubmission, Assessment, AssessmentResult, CourseResult
from accounts.permissions import HasPermissionCode
from accounts.scoping import user_scope, SCOPE_ALL, SCOPE_LEARNER
from academics.permissions import IsCourseOfferingInstructor
from .serializers import AcademicTermSerializer, CourseSerializer, CourseOfferingSerializer, \
    CourseEnrollmentSerializer, WeeklyRoutineSerializer, RoutineSlotSerializer, GenerateSessionsSerializer, \
    ClassSessionSerializer, AttendanceSerializer, AssignmentSerializer, AssignmentSubmissionSerializer, \
    AssessmentSerializer, AssessmentResultSerializer, CourseResultSerializer
from .services import AcademicTermService, RoutineSessionGenerator
from .filters import (
    AcademicTermFilter, AssessmentFilter, AssessmentResultFilter, AssignmentFilter,
    AssignmentSubmissionFilter, AttendanceFilter, ClassSessionFilter, CourseEnrollmentFilter,
    CourseFilter, CourseOfferingFilter, CourseResultFilter, RoutineSlotFilter,
)


def _resolve_institution(user, serializer):
    """
    Institution for a new institution-owned row: whatever a platform admin
    explicitly chose, otherwise the caller's own institution.
    """
    chosen = serializer.validated_data.get("institution")
    if chosen is not None:
        return chosen
    if user.institution_id is None:
        raise drf_serializers.ValidationError(
            {"institution": "Your account is not assigned to an institution."}
        )
    return user.institution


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
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = AcademicTermFilter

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

        # platform admins see all
        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return AcademicTerm.objects.all()

        if scope == SCOPE_LEARNER or not user.institution_id:
            return AcademicTerm.objects.none()

        # institution-scoped
        return AcademicTerm.objects.filter(
            institution=user.institution
        )

    def perform_create(self, serializer):
        term = serializer.save(
            institution=_resolve_institution(self.request.user, serializer),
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
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = CourseFilter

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

    # NOTE: previously list/retrieve were AllowAny, but get_queryset() below
    # unconditionally reads user.institution, which doesn't exist on
    # AnonymousUser and would 500 every anonymous request. There's a
    # dedicated public-facing app (`public_courses/`) for anonymous access,
    # so this internal endpoint now simply requires authentication for all
    # actions rather than special-casing list/retrieve.

    def get_queryset(self):
        user = self.request.user
        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return Course.objects.all().prefetch_related("instructors")

        if scope == SCOPE_LEARNER or not user.institution_id:
            return Course.objects.none()

        return Course.objects.filter(
            institution=user.institution
        ).prefetch_related("instructors")

    def perform_create(self, serializer):
        serializer.save(
            institution=_resolve_institution(self.request.user, serializer),
            created_by=self.request.user,
            updated_by=self.request.user
        )

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)


class CourseOfferingViewSet(ModelViewSet):
    serializer_class = CourseOfferingSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permission = "COURSES_OFFER"

    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = CourseOfferingFilter
    search_fields = ["course__title", "course__code", "section_code"]
    ordering_fields = ["created_at", "start_date"]
    ordering = ["-created_at"]

    def get_course_offering_for_object(self, obj):
        return obj

    def get_queryset(self):
        user = self.request.user

        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return CourseOffering.objects.select_related(
                "course", "academic_term"
            ).prefetch_related("instructors__user")

        if scope == SCOPE_LEARNER or not user.institution_id:
            return CourseOffering.objects.none()

        return CourseOffering.objects.filter(
            institution=user.institution
        ).select_related("course", "academic_term").prefetch_related("instructors__user")

    def perform_create(self, serializer):
        serializer.save(
            institution=_resolve_institution(self.request.user, serializer),
            created_by=self.request.user,
            updated_by=self.request.user
        )

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)


class CourseEnrollmentViewSet(ModelViewSet):
    serializer_class = CourseEnrollmentSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode]

    required_permissions = {
        "GET": ["COURSES_VIEW", "LEARNER_ACCESS"],
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = CourseEnrollmentFilter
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

        # Platform admin → everything
        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return CourseEnrollment.objects.select_related(
                "student",
                "course_offering",
                "course_offering__course",
                "course_offering__academic_term",
            )

        # student → only own enrollments
        if scope == SCOPE_LEARNER:
            return CourseEnrollment.objects.filter(
                student=user
            ).select_related(
                "course_offering",
                "course_offering__course",
                "course_offering__academic_term",
            )

        # Admin / coordinator / others → institution scope
        if not user.institution_id:
            return CourseEnrollment.objects.none()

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
        "GET": ["COURSES_VIEW", "LEARNER_ACCESS"],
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

        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return qs

        if scope == SCOPE_LEARNER:
            return qs.filter(
                slots__course_offering__enrollments__student=user
            ).distinct()

        if not user.institution_id:
            return qs.none()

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
        "GET": ["COURSES_VIEW", "LEARNER_ACCESS"],
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = RoutineSlotFilter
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

        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return qs

        if scope == SCOPE_LEARNER:
            return qs.filter(
                course_offering__enrollments__student=user
            ).distinct()

        if not user.institution_id:
            return qs.none()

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
        "GET": ["COURSES_VIEW", "LEARNER_ACCESS"],
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = ClassSessionFilter
    ordering_fields = ["session_date"]
    ordering = ["-session_date"]

    def get_course_offering_id_for_create(self, request):
        return request.data.get("course_offering")

    def get_queryset(self):
        user = self.request.user

        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return ClassSession.objects.select_related(
                "course_offering"
            )

        # Students → only their sessions
        if scope == SCOPE_LEARNER:
            return ClassSession.objects.filter(
                course_offering__enrollments__student=user
            ).distinct()

        if not user.institution_id:
            return ClassSession.objects.none()

        return ClassSession.objects.filter(
            course_offering__institution=user.institution
        ).select_related("course_offering")


class AttendanceViewSet(ModelViewSet):
    serializer_class = AttendanceSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permissions = {
        "GET": ["COURSES_VIEW", "LEARNER_ACCESS"],
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = AttendanceFilter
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

        # Platform admin → everything
        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return Attendance.objects.select_related(
                "student",
                "class_session",
                "class_session__course_offering",
            )

        # Student → only own attendance
        if scope == SCOPE_LEARNER:
            return Attendance.objects.filter(
                student=user
            ).select_related(
                "class_session",
                "class_session__course_offering",
            )

        # Admin / teacher → institution scope
        if not user.institution_id:
            return Attendance.objects.none()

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
        "GET": ["COURSES_VIEW", "LEARNER_ACCESS"],
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = AssignmentFilter
    search_fields = ["title"]
    ordering_fields = ["due_at", "created_at"]
    ordering = ["-due_at"]

    def get_course_offering_id_for_create(self, request):
        return request.data.get("course_offering")

    def get_queryset(self):
        user = self.request.user

        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return Assignment.objects.select_related("course_offering")

        if scope == SCOPE_LEARNER:
            return Assignment.objects.filter(
                course_offering__enrollments__student=user
            ).distinct()

        if not user.institution_id:
            return Assignment.objects.none()

        return Assignment.objects.filter(
            course_offering__institution=user.institution
        ).select_related("course_offering")

    def perform_create(self, serializer):
        assignment = serializer.save(
            created_by=self.request.user,
            updated_by=self.request.user
        )
        # Tell enrolled students (gradebook owns the side effect).
        from gradebook.grading import after_assignment_published
        after_assignment_published(assignment, self.request.user, self.request)

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)


class AssignmentSubmissionViewSet(ModelViewSet):
    serializer_class = AssignmentSubmissionSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permissions = {
        "GET": ["COURSES_VIEW", "LEARNER_ACCESS"],
        "POST": ["COURSES_VIEW", "LEARNER_ACCESS"],     # students submit
        "PUT": "COURSES_MANAGE",    # grading
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = AssignmentSubmissionFilter
    search_fields = ["student__full_name"]
    ordering_fields = ["submitted_at"]
    ordering = ["-submitted_at"]

    def get_course_offering_for_object(self, obj):
        return obj.assignment.course_offering

    def get_queryset(self):
        user = self.request.user

        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return AssignmentSubmission.objects.select_related(
                "student", "assignment"
            )

        if scope == SCOPE_LEARNER:
            return AssignmentSubmission.objects.filter(
                student=user
            ).select_related("assignment", "attachment")

        if not user.institution_id:
            return AssignmentSubmission.objects.none()

        return AssignmentSubmission.objects.filter(
            assignment__course_offering__institution=user.institution
        ).select_related("student", "assignment", "attachment")

    def perform_create(self, serializer):
        serializer.save(student=self.request.user)

    def perform_update(self, serializer):
        previous = serializer.instance.marks_obtained
        submission = serializer.save(
            graded_by=self.request.user,
            graded_at=now()
        )
        if submission.marks_obtained is not None and submission.marks_obtained != previous:
            from gradebook.grading import after_submission_graded
            from gradebook.models import RevisionRequest
            RevisionRequest.objects.filter(submission=submission).delete()
            after_submission_graded(submission, self.request.user, self.request, previous)


class AssessmentViewSet(ModelViewSet):
    serializer_class = AssessmentSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = AssessmentFilter
    ordering = ["assessment_date"]
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permissions = {
        "GET": ["COURSES_VIEW", "LEARNER_ACCESS"],
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    def get_course_offering_id_for_create(self, request):
        return request.data.get("course_offering")

    def get_queryset(self):
        user = self.request.user

        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return Assessment.objects.all()

        if scope == SCOPE_LEARNER:
            return Assessment.objects.filter(
                course_offering__enrollments__student=user
            ).distinct()

        if not user.institution_id:
            return Assessment.objects.none()

        return Assessment.objects.filter(
            course_offering__institution=user.institution
        )

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user, updated_by=self.request.user)

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)


class AssessmentResultViewSet(ModelViewSet):
    serializer_class = AssessmentResultSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = AssessmentResultFilter
    ordering = ["-id"]
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    required_permissions = {
        "GET": ["COURSES_VIEW", "LEARNER_ACCESS"],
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

        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return AssessmentResult.objects.select_related(
                "assessment", "enrollment"
            )

        if scope == SCOPE_LEARNER:
            return AssessmentResult.objects.filter(
                enrollment__student=user
            )

        if not user.institution_id:
            return AssessmentResult.objects.none()

        return AssessmentResult.objects.filter(
            enrollment__course_offering__institution=user.institution
        ).select_related("assessment", "enrollment")

    def perform_create(self, serializer):
        serializer.save(graded_by=self.request.user)

    def perform_update(self, serializer):
        serializer.save(graded_by=self.request.user)


class CourseResultViewSet(ModelViewSet):
    serializer_class = CourseResultSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = CourseResultFilter
    ordering = ["-id"]
    permission_classes = [IsAuthenticated, HasPermissionCode, IsCourseOfferingInstructor]

    def get_course_offering_for_object(self, obj):
        return obj.enrollment.course_offering

    def get_course_offering_id_for_create(self, request):
        enrollment_id = request.data.get("enrollment")
        if not enrollment_id:
            return None
        return CourseEnrollment.objects.filter(
            pk=enrollment_id
        ).values_list("course_offering_id", flat=True).first()

    required_permissions = {
        "GET": ["COURSES_VIEW", "LEARNER_ACCESS"],
        "POST": "COURSES_MANAGE",
        "PUT": "COURSES_MANAGE",
        "PATCH": "COURSES_MANAGE",
        "DELETE": "COURSES_MANAGE",
    }

    def get_queryset(self):
        user = self.request.user

        scope = user_scope(user)
        if scope == SCOPE_ALL:
            return CourseResult.objects.all()

        if scope == SCOPE_LEARNER:
            return CourseResult.objects.filter(
                enrollment__student=user,
                published_at__isnull=False,
            ).select_related("enrollment")

        if not user.institution_id:
            return CourseResult.objects.none()

        return CourseResult.objects.filter(
            enrollment__course_offering__institution=user.institution
        )
