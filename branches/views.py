from rest_framework import viewsets
from rest_framework.permissions import AllowAny

from accounts.permissions import CanManageContent, can_manage_content
from rest_framework.filters import SearchFilter, OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend
from .models import Branch
from .serializers import BranchSerializer

class BranchViewSet(viewsets.ModelViewSet):
    queryset = Branch.objects.all()
    serializer_class = BranchSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['is_active']
    search_fields = ['name', 'code', 'address']
    ordering_fields = ['name', 'created_at']
    ordering = ['name']

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            permission_classes = [AllowAny]
        else:
            permission_classes = [CanManageContent]
        return [permission() for permission in permission_classes]

    def get_queryset(self):
        user = self.request.user
        if can_manage_content(user):
            return Branch.objects.all()
        return Branch.objects.filter(is_active=True)
