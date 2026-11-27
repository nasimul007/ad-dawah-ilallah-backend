from rest_framework import viewsets
from rest_framework.permissions import AllowAny

from accounts.permissions import CanManageContent, can_manage_content
from rest_framework.filters import SearchFilter, OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend
from .models import News
from .serializers import NewsSerializer

class NewsViewSet(viewsets.ModelViewSet):
    queryset = News.objects.all()
    serializer_class = NewsSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['category', 'is_published']
    search_fields = ['title', 'content']
    ordering_fields = ['date', 'created_at']
    ordering = ['-date']

    def get_permissions(self):
        # GET (list/retrieve) is public; POST, PUT, PATCH, DELETE are admin-only
        if self.action in ['list', 'retrieve']:
            permission_classes = [AllowAny]
        else:
            permission_classes = [CanManageContent]
        return [permission() for permission in permission_classes]

    def get_queryset(self):
        user = self.request.user
        if can_manage_content(user):
            return News.objects.all()
        return News.objects.filter(is_published=True)
