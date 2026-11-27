from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from rest_framework.views import APIView

from academics.models import Course, CourseEnrollment, CourseOffering
from courses.models import CourseContent
from accounts.scoping import is_platform_admin, same_institution
from analytics.audit import log_action
from engagement.services import notify

from . import services
from .models import Bookmark, Certificate, LessonNote, LessonProgress
from .serializers import (
    BookmarkSerializer, CertificateSerializer, ContentRefSerializer, HeartbeatSerializer,
    IssueCertificatesSerializer, LessonNoteSerializer, LessonProgressSerializer,
    PublicCertificateSerializer, RevokeSerializer,
)


class HeartbeatThrottle(UserRateThrottle):
    """Heartbeats get their own budget so a playing video can't exhaust the global one."""

    scope = "learning_heartbeat"
    rate = "40/min"


class VerifyThrottle(AnonRateThrottle):
    scope = "certificate_verify"
    rate = "30/min"


def _int_param(request, name):
    value = request.query_params.get(name)
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValidationError({name: "Must be an integer."})


# ── Progress ─────────────────────────────────────────────────────────────────

class LessonProgressViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """
    GET  progress/?course=&content=     own progress rows
    POST progress/heartbeat/            upsert from the player
    POST progress/complete/  {content}  mark complete
    POST progress/incomplete/ {content} mark incomplete
    """

    serializer_class = LessonProgressSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = LessonProgress.objects.filter(user=self.request.user).select_related("content__module")
        course = _int_param(self.request, "course")
        if course:
            qs = qs.filter(content__module__course_id=course)
        content = _int_param(self.request, "content")
        if content:
            qs = qs.filter(content_id=content)
        return qs

    def get_throttles(self):
        if self.action == "heartbeat":
            return [HeartbeatThrottle()]
        return super().get_throttles()

    @action(detail=False, methods=["post"])
    def heartbeat(self, request):
        ser = HeartbeatSerializer(data=request.data, context={"request": request})
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        progress = services.record_heartbeat(
            request.user,
            d["content"],
            position=d.get("position_seconds"),
            duration=d.get("duration_seconds"),
            delta=d.get("delta_seconds"),
            percent=d.get("progress_percent"),
        )
        return Response(LessonProgressSerializer(progress).data)

    def _set(self, request, completed):
        ser = ContentRefSerializer(data=request.data, context={"request": request})
        ser.is_valid(raise_exception=True)
        progress = services.set_completion(request.user, ser.validated_data["content"], completed)
        return Response(LessonProgressSerializer(progress).data)

    @action(detail=False, methods=["post"])
    def complete(self, request):
        return self._set(request, True)

    @action(detail=False, methods=["post"])
    def incomplete(self, request):
        return self._set(request, False)


def _video_info(content):
    try:
        video = content.video
    except Exception:
        return None
    if video is None or not video.youtube_video_id:
        return None
    return {
        "youtube_video_id": video.youtube_video_id,
        "duration_seconds": video.duration_seconds,
        "ready": video.is_ready,
    }


class CourseLearningView(APIView):
    """
    GET courses/<course_id>/ - the player's outline: modules, lessons, my
    progress per lesson and the course summary. Learners without an active
    enrollment get only the free lessons (others come back locked, without
    their body or media URL).
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, course_id):
        course = get_object_or_404(Course, pk=course_id)
        access = services.course_access(request.user, course)
        if access is None:
            raise PermissionDenied("You must be actively enrolled in this course to access its lessons.")

        contents = list(
            CourseContent.objects.filter(module__course_id=course.id)
            .select_related("module", "video")
            .order_by("module__order", "module__id", "order", "id")
        )
        summary = services.course_summary(request.user, course, contents)
        progress = summary.pop("_progress")

        enrollment = (
            CourseEnrollment.objects.filter(student=request.user, course_offering__course=course, status="active")
            .select_related("course_offering")
            .order_by("-created_at")
            .first()
        )

        modules = []
        by_module = {}
        for module in course.modules.all().order_by("order", "id"):
            entry = {
                "id": module.id,
                "title": module.title,
                "description": module.description or "",
                "order": module.order,
                "total": 0,
                "completed": 0,
                "lessons": [],
            }
            by_module[module.id] = entry
            modules.append(entry)

        for c in contents:
            locked = access != "full" and not c.is_free
            p = progress.get(c.id)
            entry = by_module[c.module_id]
            entry["total"] += 1
            if p and p.status == LessonProgress.STATUS_COMPLETED:
                entry["completed"] += 1
            entry["lessons"].append(
                {
                    "id": c.id,
                    "module": c.module_id,
                    "title": c.title,
                    "content_type": c.content_type,
                    "duration_minutes": c.duration_minutes,
                    "order": c.order,
                    "is_free": c.is_free,
                    "locked": locked,
                    "content": None if locked else (c.content or ""),
                    "file_url": None if locked else (c.file_url or ""),
                    "video": None if locked else _video_info(c),
                    "progress": {
                        "status": p.status if p else LessonProgress.STATUS_NOT_STARTED,
                        "progress_percent": p.progress_percent if p else 0,
                        "last_position_seconds": p.last_position_seconds if p else 0,
                        "completed_at": p.completed_at if p else None,
                    },
                }
            )

        return Response(
            {
                "course": {
                    "id": course.id,
                    "code": course.code,
                    "title": course.title,
                    "description": course.description or "",
                    "thumbnail_url": course.thumbnail_url or "",
                },
                "access": access,
                "offering": (
                    {
                        "id": enrollment.course_offering_id,
                        "section_code": enrollment.course_offering.section_code or "",
                        "enrollment": enrollment.id,
                    }
                    if enrollment
                    else None
                ),
                "summary": summary,
                "modules": modules,
            }
        )


class ContinueLearningView(APIView):
    """GET continue/ - every active enrollment with its progress, most recent first."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        enrollments = (
            CourseEnrollment.objects.filter(student=request.user, status="active")
            .select_related("course_offering__course", "course_offering__academic_term")
            .order_by("-created_at")
        )
        seen = set()
        items = []
        for e in enrollments:
            course = e.course_offering.course
            if course.id in seen:
                continue
            seen.add(course.id)
            summary = services.course_summary(request.user, course)
            summary.pop("_progress")
            items.append(
                {
                    "enrollment": e.id,
                    "course_offering": e.course_offering_id,
                    "course": {
                        "id": course.id,
                        "code": course.code,
                        "title": course.title,
                        "thumbnail_url": course.thumbnail_url or "",
                    },
                    "term": getattr(e.course_offering.academic_term, "name", ""),
                    **summary,
                }
            )
        items.sort(
            key=lambda i: i["last_activity"].timestamp() if i["last_activity"] else 0,
            reverse=True,
        )
        return Response(items)


class LearningStatsView(APIView):
    """GET stats/ - streak, time learned this week, totals."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(services.learning_stats(request.user))


# ── Notes & bookmarks ───────────────────────────────────────────────────────

class _OwnLessonDataViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated]
    model = None

    def get_queryset(self):
        qs = self.model.objects.filter(user=self.request.user).select_related("content__module__course")
        content = _int_param(self.request, "content")
        if content:
            qs = qs.filter(content_id=content)
        course = _int_param(self.request, "course")
        if course:
            qs = qs.filter(content__module__course_id=course)
        return qs

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class LessonNoteViewSet(_OwnLessonDataViewSet):
    """Timestamped personal notes on a lesson. ?content= / ?course= filters."""

    serializer_class = LessonNoteSerializer
    model = LessonNote


class BookmarkViewSet(_OwnLessonDataViewSet):
    """Bookmarked lessons. ?content= / ?course= filters."""

    serializer_class = BookmarkSerializer
    model = Bookmark


# ── Certificates ─────────────────────────────────────────────────────────────

class CertificateViewSet(viewsets.ReadOnlyModelViewSet):
    """
    GET  certificates/                    learners: own; CERTIFICATES_MANAGE: institution (?mine=1 for own)
    GET  certificates/eligibility/?course_offering=   staff: roster with eligibility
    POST certificates/issue/  {enrollments?|course_offering, force?}
    POST certificates/<id>/revoke/ {reason}
    """

    serializer_class = CertificateSerializer
    permission_classes = [IsAuthenticated]

    def _manager(self):
        return services.can_manage_certificates(self.request.user)

    def get_queryset(self):
        user = self.request.user
        qs = Certificate.objects.select_related("enrollment__course_offering")
        mine = self.request.query_params.get("mine") in ("1", "true")
        if not self._manager() or (self.action == "list" and mine):
            return qs.filter(student=user)
        if not is_platform_admin(user):
            scope = Q(student=user)
            if user.institution_id:
                scope |= Q(institution_id=user.institution_id)
            qs = qs.filter(scope)
        offering = _int_param(self.request, "course_offering")
        if offering:
            qs = qs.filter(enrollment__course_offering_id=offering)
        revoked = self.request.query_params.get("revoked")
        if revoked in ("true", "false"):
            qs = qs.filter(is_revoked=revoked == "true")
        return qs

    def _require_manager(self):
        if not self._manager():
            raise PermissionDenied("You do not have permission to manage certificates.")

    def _offering(self, offering_id):
        offering = get_object_or_404(CourseOffering.objects.select_related("course"), pk=offering_id)
        if not same_institution(self.request.user, offering.institution_id):
            raise PermissionDenied("This course offering belongs to another institution.")
        return offering

    @action(detail=False, methods=["get"])
    def eligibility(self, request):
        self._require_manager()
        offering_id = _int_param(request, "course_offering")
        if not offering_id:
            raise ValidationError({"course_offering": "This query parameter is required."})
        offering = self._offering(offering_id)
        enrollments = list(
            CourseEnrollment.objects.filter(course_offering=offering, status__in=["active", "completed"])
            .select_related("student", "course_offering")
            .order_by("student__full_name", "student__username")
        )
        info = services.bulk_eligibility(enrollments)
        certs = {c.enrollment_id: c for c in Certificate.objects.filter(enrollment__in=enrollments)}
        rows = []
        for e in enrollments:
            i = info[e.id]
            cert = certs.get(e.id)
            result = i["result"]
            rows.append(
                {
                    "enrollment": e.id,
                    "status": e.status,
                    "student": {
                        "id": e.student_id,
                        "full_name": e.student.full_name or e.student.username,
                        "username": e.student.username,
                    },
                    "completion_percent": i["completion_percent"],
                    "result": (
                        {"grade": result.grade, "result_status": result.result_status} if result else None
                    ),
                    "eligible": i["eligible"],
                    "reason": i["reason"],
                    "certificate": (
                        {"id": cert.id, "code": cert.code, "is_revoked": cert.is_revoked, "issue_date": cert.issue_date}
                        if cert
                        else None
                    ),
                }
            )
        return Response(
            {
                "course_offering": {
                    "id": offering.id,
                    "course_title": offering.course.title,
                    "course_code": offering.course.code,
                },
                "results": rows,
            }
        )

    @action(detail=False, methods=["post"])
    def issue(self, request):
        self._require_manager()
        ser = IssueCertificatesSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data

        qs = CourseEnrollment.objects.select_related(
            "student", "course_offering__course", "course_offering__institution", "course_offering__academic_term"
        )
        if d.get("course_offering"):
            offering = self._offering(d["course_offering"])
            qs = qs.filter(course_offering=offering)
        if d.get("enrollments"):
            qs = qs.filter(pk__in=d["enrollments"])
        enrollments = list(qs)
        if not is_platform_admin(request.user):
            if any(e.course_offering.institution_id != request.user.institution_id for e in enrollments):
                raise PermissionDenied("Some enrollments belong to another institution.")

        info = services.bulk_eligibility(enrollments)
        issued, skipped, unchanged = [], [], []
        for e in enrollments:
            i = info[e.id]
            if not i["eligible"] and not d["force"]:
                skipped.append({"enrollment": e.id, "reason": i["reason"]})
                continue
            if e.status not in ("active", "completed"):
                skipped.append({"enrollment": e.id, "reason": "enrollment_inactive"})
                continue
            cert, created = services.issue_certificate(e, request.user, i)
            if not created:
                unchanged.append(cert.id)
                continue
            issued.append(cert)
            log_action(
                request.user, "certificate.issue", target=cert,
                summary=f"Issued certificate {cert.code} to {cert.student_name} for {cert.course_title}",
                changes={"forced": bool(d["force"] and not i["eligible"]), "reason": i["reason"]},
                request=request, institution=e.course_offering.institution,
            )
            notify(
                e.student, "certificate_issued",
                title=f"Certificate issued: {cert.course_title}",
                body="Your certificate of completion is ready to view and download.",
                link="/certificates", data={"certificate": cert.id, "code": cert.code}, email=True,
            )
        return Response(
            {
                "issued": CertificateSerializer(issued, many=True).data,
                "skipped": skipped,
                "unchanged": unchanged,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"])
    def revoke(self, request, pk=None):
        self._require_manager()
        cert = self.get_object()
        if not same_institution(request.user, cert.institution_id):
            raise PermissionDenied("This certificate belongs to another institution.")
        ser = RevokeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        if not cert.is_revoked:
            cert.is_revoked = True
            cert.revoked_at = timezone.now()
            cert.revoked_by = request.user
            cert.revoked_reason = ser.validated_data.get("reason", "")
            cert.save(update_fields=["is_revoked", "revoked_at", "revoked_by", "revoked_reason", "updated_at"])
            log_action(
                request.user, "certificate.revoke", target=cert,
                summary=f"Revoked certificate {cert.code} ({cert.student_name}, {cert.course_title})",
                changes={"reason": cert.revoked_reason}, request=request,
            )
        return Response(CertificateSerializer(cert).data)


class VerifyCertificateView(APIView):
    """GET verify/<code>/ - public check of a certificate code."""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [VerifyThrottle]

    def get(self, request, code):
        cert = Certificate.objects.filter(code=(code or "").strip().upper()).first()
        if cert is None:
            return Response({"status": "not_found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(PublicCertificateSerializer(cert).data)
