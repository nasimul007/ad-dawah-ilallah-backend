from rest_framework import viewsets
from rest_framework.permissions import AllowAny

from accounts.permissions import CanViewFormResponses
from rest_framework.throttling import ScopedRateThrottle
from forms.models import QuranAndDeenCourse
from forms.serializers import QuranAndDeenCourseSerializer


class QuranAndDeenCourseViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Quran and Deen Course Registration.
    POST (create) is public, other operations require admin authentication.
    """
    queryset = QuranAndDeenCourse.objects.all().order_by("-created_at")
    serializer_class = QuranAndDeenCourseSerializer

    def get_permissions(self):
        """
        Allow public access for POST (create), require admin for other operations.
        """
        if self.action == "create":
            permission_classes = [AllowAny]
        else:
            permission_classes = [CanViewFormResponses]
        return [permission() for permission in permission_classes]

    def get_throttles(self):
        """
        Public POSTs get a shared spam-protection throttle scope; other
        (admin-only) actions are unthrottled.
        """
        if self.action == "create":
            self.throttle_scope = "public_form"
            return [ScopedRateThrottle()]
        return super().get_throttles()


