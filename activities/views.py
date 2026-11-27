from rest_framework import viewsets
from rest_framework.permissions import AllowAny

from accounts.permissions import CanManageContent, can_manage_content
from rest_framework.filters import SearchFilter, OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend
from .models import Activity
from .serializers import ActivitySerializer

class ActivityViewSet(viewsets.ModelViewSet):
    queryset = Activity.objects.all()
    serializer_class = ActivitySerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['is_published']
    search_fields = ['title', 'content']
    ordering_fields = ['date', 'created_at']
    ordering = ['-date']

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            permission_classes = [AllowAny]
        else:
            permission_classes = [CanManageContent]
        return [permission() for permission in permission_classes]

    def get_queryset(self):
        user = self.request.user
        if can_manage_content(user):
            return Activity.objects.all()
        return Activity.objects.filter(is_published=True)
