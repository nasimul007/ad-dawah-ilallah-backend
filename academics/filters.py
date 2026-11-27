"""
Query-string filters for the academics endpoints.

Parameter names match what the frontend sends (lib/api/*.ts). Before these
existed the viewsets only had Search/Ordering backends, so params like
`?course_offering=` or `?status=` were silently ignored and returned every
row in scope.
"""
import django_filters as df

from academics.models import (
    AcademicTerm, Assessment, AssessmentResult, Assignment, AssignmentSubmission,
    Attendance, ClassSession, Course, CourseEnrollment, CourseOffering, CourseResult,
    RoutineSlot,
)


class AcademicTermFilter(df.FilterSet):
    class Meta:
        model = AcademicTerm
        fields = ["is_current"]


class CourseFilter(df.FilterSet):
    class Meta:
        model = Course
        fields = ["level", "category", "is_active", "is_published"]


class CourseOfferingFilter(df.FilterSet):
    term = df.NumberFilter(field_name="academic_term_id")

    class Meta:
        model = CourseOffering
        fields = ["status", "course", "academic_term", "mode"]


class CourseEnrollmentFilter(df.FilterSet):
    class Meta:
        model = CourseEnrollment
        fields = ["status", "course_offering", "student", "enrollment_source"]


class RoutineSlotFilter(df.FilterSet):
    class Meta:
        model = RoutineSlot
        fields = ["course_offering", "weekday"]


class ClassSessionFilter(df.FilterSet):
    session_date_after = df.DateFilter(field_name="session_date", lookup_expr="gte")
    session_date_before = df.DateFilter(field_name="session_date", lookup_expr="lte")

    class Meta:
        model = ClassSession
        fields = ["course_offering", "class_type", "session_date"]


class AttendanceFilter(df.FilterSet):
    start_date = df.DateFilter(field_name="class_session__session_date", lookup_expr="gte")
    end_date = df.DateFilter(field_name="class_session__session_date", lookup_expr="lte")
    course_offering = df.NumberFilter(field_name="class_session__course_offering_id")

    class Meta:
        model = Attendance
        fields = ["class_session", "student", "status"]


class AssignmentFilter(df.FilterSet):
    due_after = df.IsoDateTimeFilter(field_name="due_at", lookup_expr="gte")
    due_before = df.IsoDateTimeFilter(field_name="due_at", lookup_expr="lte")

    class Meta:
        model = Assignment
        fields = ["course_offering", "type"]


class AssignmentSubmissionFilter(df.FilterSet):
    class Meta:
        model = AssignmentSubmission
        fields = ["assignment", "student"]


class AssessmentFilter(df.FilterSet):
    class Meta:
        model = Assessment
        fields = ["course_offering", "type"]


class AssessmentResultFilter(df.FilterSet):
    course_offering = df.NumberFilter(field_name="assessment__course_offering_id")

    class Meta:
        model = AssessmentResult
        fields = ["assessment", "enrollment"]


class CourseResultFilter(df.FilterSet):
    course_offering = df.NumberFilter(field_name="enrollment__course_offering_id")

    class Meta:
        model = CourseResult
        fields = ["enrollment", "result_status"]
