"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.contrib import admin
from django.urls import path, include
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView


urlpatterns = [
    path('admin/', admin.site.urls),
    path("api/accounts/", include("accounts.urls")),
    path("api/academics/", include("academics.urls")),
    path("api/forms/", include("forms.urls")),
    path("api/courses/", include("courses.urls")),
    # path("api/payments/", include("payments.urls")),
    # path("api/enrollments/", include("enrollments.urls")),
    path("api/videos/", include("videos.urls")),
    path("api/funds/", include("funds.urls")),
    path("api/news/", include("news.urls")),
    path("api/institutions/", include("institutions.urls")),
    path("api/activities/", include("activities.urls")),
    path("api/branches/", include("branches.urls")),
    path("api/public-courses/", include("public_courses.urls")),
    path("api/files/", include("files.urls")),
    path("api/exams/", include("exams.urls")),
    path("api/gradebook/", include("gradebook.urls")),
    path("api/catalog/", include("catalog.urls")),
    path("api/learning/", include("learning.urls")),
    path("api/engagement/", include("engagement.urls")),
    path("api/analytics/", include("analytics.urls")),
]

# Swagger/Redoc/schema publish the whole API surface, so only expose them
# when explicitly enabled (see settings.EXPOSE_API_DOCS). SERVE_PERMISSIONS
# also restricts them to staff when DEBUG is False, as defence in depth.
if settings.EXPOSE_API_DOCS:
    urlpatterns += [
        path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
        path('api/schema/swagger-ui/', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
        path('api/schema/redoc/', SpectacularRedocView.as_view(url_name='schema'), name='redoc'),
    ]
