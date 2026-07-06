from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from courses.models import Module, CourseContent
from courses.permissions import IsActiveEnrolledOrAdmin
from courses.serializers import (
    ModuleSerializer,
    CourseContentSerializer,
)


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
        """Filter by course if provided."""
        queryset = super().get_queryset()
        course_id = self.request.query_params.get("course", None)
        if course_id:
            queryset = queryset.filter(course_id=course_id)
        return queryset

    def list(self, request, *args, **kwargs):
        """
        Students must supply ?course=<id>. Admins can list all without it.
        """
        from courses.permissions import _is_admin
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
        serializer = CourseContentSerializer(contents, many=True)
        return Response(serializer.data)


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
        """Filter by module if provided."""
        queryset = super().get_queryset()
        module_id = self.request.query_params.get("module", None)
        if module_id:
            queryset = queryset.filter(module_id=module_id)
        return queryset
