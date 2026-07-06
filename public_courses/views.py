from rest_framework import viewsets
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.filters import SearchFilter, OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend
from .models import PublicCourse
from .serializers import PublicCourseSerializer


class PublicCourseViewSet(viewsets.ModelViewSet):
    """
    CRUD for public-facing landing page courses.
    - GET (list/retrieve): public, no auth required.
    - POST/PUT/PATCH/DELETE: admin-only.
    """
    queryset = PublicCourse.objects.all()
    serializer_class = PublicCourseSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['category', 'level', 'is_published']
    search_fields = ['title', 'description', 'category']
    ordering_fields = ['order', 'title', 'created_at']
    ordering = ['order', 'title']

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [AllowAny()]
        return [IsAdminUser()]

    def get_queryset(self):
        user = self.request.user
        is_admin = (
            user and user.is_authenticated and (
                user.is_staff or user.is_superuser or
                getattr(user, 'username', None) == 'admin' or
                (hasattr(user, 'roles') and user.roles.filter(code='admin').exists())
            )
        )
        if is_admin:
            return PublicCourse.objects.all()
        return PublicCourse.objects.filter(is_published=True)
