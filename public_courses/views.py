from rest_framework import viewsets
from rest_framework.permissions import AllowAny

from accounts.permissions import CanManageContent, can_manage_content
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
        return [CanManageContent()]

    def get_queryset(self):
        user = self.request.user
        if can_manage_content(user):
            return PublicCourse.objects.all()
        return PublicCourse.objects.filter(is_published=True)
