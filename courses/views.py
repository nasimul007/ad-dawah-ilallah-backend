from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from accounts.scoping import is_platform_admin

from courses.models import Module, CourseContent
from courses.permissions import IsActiveEnrolledOrAdmin, _is_admin, _can_manage_course
from courses.serializers import (
    ModuleSerializer,
    CourseContentSerializer,
)


def _scope_to_manager_institution(queryset, user, course_path):
    """Course managers only see their own institution's course content."""
    if is_platform_admin(user):
        return queryset
    return queryset.filter(**{f"{course_path}__institution_id": user.institution_id})


def _enrolled_course_ids(user):
    """Course IDs the user has an ACTIVE enrollment in (via any offering)."""
    from academics.models import CourseEnrollment
    return CourseEnrollment.objects.filter(
        student=user, status="active"
    ).values_list("course_offering__course_id", flat=True)


class ModuleViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Module model.

    Access rules:
    - Admin / staff / super_admin → full CRUD.
    - Authenticated students → read-only (GET).
        Pass ?course=<id> on list; must be actively enrolled in that course.
        Detail endpoints derive the course from the module object.
    """
    queryset = Module.objects.all().select_related("course").order_by("order", "-created_at")
    serializer_class = ModuleSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    ordering_fields = ["order", "created_at", "title"]

    permission_classes = [IsAuthenticated, IsActiveEnrolledOrAdmin]

    def get_queryset(self):
        """
        Filter by course if provided. Non-admins are ALWAYS constrained to
        courses they are actively enrolled in, regardless of query params,
        so an omitted or forged ?course= can never widen the result set.
        """
        queryset = super().get_queryset()
        user = self.request.user
        if _is_admin(user):
            queryset = _scope_to_manager_institution(queryset, user, "course")
        else:
            queryset = queryset.filter(course_id__in=_enrolled_course_ids(user))
        course_id = self.request.query_params.get("course", None)
        if course_id:
            queryset = queryset.filter(course_id=course_id)
        return queryset

    def list(self, request, *args, **kwargs):
        """
        Students must supply ?course=<id>. Admins can list all without it.
        """
        if not _is_admin(request.user) and not request.query_params.get("course"):
            return Response(
                {"detail": "Please provide ?course=<id> to list modules."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().list(request, *args, **kwargs)

    @action(detail=True, methods=["get"])
    def contents(self, request, pk=None):
        """Get all contents for a specific module (enrollment-checked via has_object_permission)."""
        module = self.get_object()
        contents = module.contents.all().order_by("order")
        page = self.paginate_queryset(contents)
        if page is not None:
            return self.get_paginated_response(CourseContentSerializer(page, many=True).data)
        serializer = CourseContentSerializer(contents, many=True)
        return Response(serializer.data)

    def perform_create(self, serializer):
        if not _can_manage_course(self.request.user, serializer.validated_data.get("course")):
            raise PermissionDenied("You cannot add modules to another institution's course.")
        serializer.save()

    def perform_update(self, serializer):
        course = serializer.validated_data.get("course", serializer.instance.course)
        if not _can_manage_course(self.request.user, course):
            raise PermissionDenied("You cannot move modules into another institution's course.")
        serializer.save()


class CourseContentViewSet(viewsets.ModelViewSet):
    """
    ViewSet for CourseContent model.

    Access rules:
    - Admin / staff / super_admin → full CRUD.
    - Authenticated students → read-only (GET).
        Pass ?module=<id> on list; enrollment is checked via module → course.
        Detail endpoints derive the course from obj.module.course_id.
    """
    queryset = (
        CourseContent.objects.all()
        .select_related("module__course")
        .order_by("order", "-created_at")
    )
    serializer_class = CourseContentSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    ordering_fields = ["order", "created_at", "title"]

    permission_classes = [IsAuthenticated, IsActiveEnrolledOrAdmin]

    def get_queryset(self):
        """
        Filter by module if provided. Non-admins are ALWAYS constrained to
        content belonging to modules of courses they are actively enrolled
        in, regardless of query params, so an omitted or forged ?module=
        can never widen the result set.
        """
        queryset = super().get_queryset()
        user = self.request.user
        if _is_admin(user):
            queryset = _scope_to_manager_institution(queryset, user, "module__course")
        else:
            queryset = queryset.filter(
                module__course_id__in=_enrolled_course_ids(user)
            )
        module_id = self.request.query_params.get("module", None)
        if module_id:
            queryset = queryset.filter(module_id=module_id)
        return queryset

    def list(self, request, *args, **kwargs):
        """
        Students must supply ?module=<id>. Admins can list all without it.
        """
        if not _is_admin(request.user) and not request.query_params.get("module"):
            return Response(
                {"detail": "Please provide ?module=<id> to list course contents."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer):
        module = serializer.validated_data.get("module")
        if not _can_manage_course(self.request.user, getattr(module, "course", None)):
            raise PermissionDenied("You cannot add content to another institution's course.")
        serializer.save()

    def perform_update(self, serializer):
        module = serializer.validated_data.get("module", serializer.instance.module)
        if not _can_manage_course(self.request.user, module.course):
            raise PermissionDenied("You cannot move content into another institution's course.")
        serializer.save()
