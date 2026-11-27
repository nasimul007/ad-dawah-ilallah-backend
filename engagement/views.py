from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, Prefetch
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.scoping import is_platform_admin

from . import access
from .jobs import publish_announcement
from .models import (
    Announcement, AnnouncementRead, AnswerVote, CourseReview, LessonAnswer, LessonQuestion,
    Notification, NotificationPreference, QuestionVote,
)
from .serializers import (
    AnnouncementSerializer, CourseReviewSerializer, LessonAnswerSerializer,
    LessonQuestionSerializer, NotificationPreferenceSerializer, NotificationSerializer,
)
from .services import notify


def _truthy(value):
    return str(value).lower() in ("1", "true", "yes", "on")


def _int_param(request, name, required=True):
    raw = request.query_params.get(name)
    if raw in (None, ""):
        if required:
            raise ValidationError({name: "This query parameter is required."})
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValidationError({name: "Must be an integer."})


# =============================================================== notifications

class NotificationViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """The caller's own notifications. ?unread=1, ?kind=a,b"""

    serializer_class = NotificationSerializer

    def get_queryset(self):
        qs = Notification.objects.filter(recipient=self.request.user)
        params = self.request.query_params
        if _truthy(params.get("unread", "")):
            qs = qs.filter(read_at__isnull=True)
        kind = params.get("kind")
        if kind:
            qs = qs.filter(kind__in=[k for k in kind.split(",") if k])
        return qs

    @action(detail=False, methods=["get"], url_path="unread-count")
    def unread_count(self, request):
        count = Notification.objects.filter(recipient=request.user, read_at__isnull=True).count()
        return Response({"count": count})

    @action(detail=True, methods=["post"])
    def read(self, request, pk=None):
        n = self.get_object()
        if n.read_at is None:
            n.read_at = timezone.now()
            n.save(update_fields=["read_at"])
        return Response(self.get_serializer(n).data)

    @action(detail=True, methods=["post"])
    def unread(self, request, pk=None):
        n = self.get_object()
        n.read_at = None
        n.save(update_fields=["read_at"])
        return Response(self.get_serializer(n).data)

    @action(detail=False, methods=["post"], url_path="mark-all-read")
    def mark_all_read(self, request):
        updated = Notification.objects.filter(
            recipient=request.user, read_at__isnull=True
        ).update(read_at=timezone.now())
        return Response({"updated": updated})


class NotificationPreferenceView(APIView):
    def _prefs(self, request):
        prefs, _ = NotificationPreference.objects.get_or_create(user=request.user)
        return prefs

    def get(self, request):
        return Response(NotificationPreferenceSerializer(self._prefs(request)).data)

    def patch(self, request):
        prefs = self._prefs(request)
        ser = NotificationPreferenceSerializer(prefs, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        groups = dict(prefs.email_groups or {})
        groups.update(ser.validated_data.pop("email_groups", {}))
        ser.save(email_groups=groups)
        return Response(NotificationPreferenceSerializer(prefs).data)

    put = patch


# =============================================================== announcements

class AnnouncementViewSet(viewsets.ModelViewSet):
    """
    Students: published institution-wide + their enrolled offerings'.
    ANNOUNCEMENTS_MANAGE holders: everything in their institution (incl. scheduled).
    ?offering=<id>, ?pinned=1, ?scope=institution
    """

    serializer_class = AnnouncementSerializer

    def get_queryset(self):
        user = self.request.user
        qs = Announcement.objects.select_related(
            "author", "course_offering", "course_offering__course"
        ).annotate(seen_total=Count("reads", distinct=True))
        qs = access.visible_announcements(user, qs)
        params = self.request.query_params
        if params.get("offering"):
            qs = qs.filter(course_offering_id=_int_param(self.request, "offering"))
        if params.get("scope") == "institution":
            qs = qs.filter(course_offering__isnull=True)
        if _truthy(params.get("pinned", "")):
            qs = qs.filter(pinned=True)
        return qs.order_by("-pinned", "-publish_at", "-id")

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        user = self.request.user
        ctx["staff_view"] = access.announcement_staff_view(user)
        ctx["seen_ids"] = set(
            AnnouncementRead.objects.filter(user=user).values_list("announcement_id", flat=True)
        )
        return ctx

    def create(self, request, *args, **kwargs):
        if not (is_platform_admin(request.user) or request.user.has_permission_code(access.ANNOUNCE_PERMISSION)):
            raise PermissionDenied("You cannot post announcements.")
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        user = self.request.user
        offering = serializer.validated_data.get("course_offering")
        institution_id = offering.institution_id if offering else user.institution_id
        if institution_id is None:
            raise ValidationError({"institution": "You are not linked to an institution."})
        ann = serializer.save(author=user, institution_id=institution_id)
        publish_announcement(ann)

    def update(self, request, *args, **kwargs):
        if not access.can_edit_announcement(request.user, self.get_object()):
            raise PermissionDenied("You cannot edit this announcement.")
        return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        ann = serializer.save()
        publish_announcement(ann)  # no-op if already notified or still scheduled

    def perform_destroy(self, instance):
        if not access.can_edit_announcement(self.request.user, instance):
            raise PermissionDenied("You cannot delete this announcement.")
        instance.delete()

    @action(detail=True, methods=["post"])
    def seen(self, request, pk=None):
        ann = self.get_object()
        AnnouncementRead.objects.get_or_create(announcement=ann, user=request.user)
        return Response({"seen": True})

    @action(detail=False, methods=["post"], url_path="seen-all")
    def seen_all(self, request):
        ids = set(self.get_queryset().filter(publish_at__lte=timezone.now()).values_list("id", flat=True))
        done = set(AnnouncementRead.objects.filter(user=request.user, announcement_id__in=ids)
                   .values_list("announcement_id", flat=True))
        AnnouncementRead.objects.bulk_create(
            [AnnouncementRead(announcement_id=i, user=request.user) for i in ids - done],
            ignore_conflicts=True,
        )
        return Response({"updated": len(ids - done)})

    @action(detail=False, methods=["get"])
    def targets(self, request):
        """Where the caller may post: institution-wide and/or specific offerings."""
        from academics.models import CourseOffering

        user = request.user
        if not (is_platform_admin(user) or user.has_permission_code(access.ANNOUNCE_PERMISSION)):
            return Response({"can_post": False, "institution": False, "offerings": []})
        can_inst = access.can_announce_institution(user, user.institution_id)
        qs = CourseOffering.objects.select_related("course", "academic_term").exclude(
            status="cancelled"
        )
        if not is_platform_admin(user):
            qs = qs.filter(institution_id=user.institution_id)
            if not can_inst:
                from django.db.models import Q
                qs = qs.filter(
                    Q(instructors__user=user) | Q(primary_educator=user) | Q(coordinator=user)
                ).distinct()
        offerings = [
            {
                "id": o.id,
                "label": f"{o.course.code} - {o.course.title}"
                + (f" ({o.section_code})" if o.section_code else ""),
                "term": o.academic_term.name,
            }
            for o in qs.order_by("-created_at")[:200]
        ]
        return Response({"can_post": True, "institution": can_inst, "offerings": offerings})


# =============================================================== lesson Q&A

def _get_content(content_id):
    from courses.models import CourseContent

    return get_object_or_404(
        CourseContent.objects.select_related("module__course"), pk=content_id
    )


class LessonQuestionViewSet(viewsets.ModelViewSet):
    """?content=<CourseContent id> (required for list), ?ordering=top|newest|unanswered"""

    serializer_class = LessonQuestionSerializer

    def _content_from_request(self):
        content = _get_content(_int_param(self.request, "content"))
        if not access.can_access_content_qa(self.request.user, content):
            raise PermissionDenied("You do not have access to this lesson's discussion.")
        return content

    def _base_qs(self):
        return LessonQuestion.objects.select_related(
            "author", "content__module__course"
        ).prefetch_related(
            Prefetch("answers", queryset=LessonAnswer.objects.select_related("author").prefetch_related("votes")),
            "votes",
        ).annotate(vote_total=Count("votes", distinct=True))

    def get_queryset(self):
        user = self.request.user
        qs = self._base_qs()
        if self.action == "list":
            content = self._content_from_request()
            qs = qs.filter(content=content)
            self._content = content
            if not access.can_moderate(user, content.module.course.institution_id):
                qs = qs.filter(is_hidden=False)
            ordering = self.request.query_params.get("ordering", "top")
            if ordering == "newest":
                qs = qs.order_by("-created_at")
            elif ordering == "unanswered":
                qs = qs.annotate(n_answers=Count("answers", distinct=True)).order_by("n_answers", "-created_at")
            else:
                qs = qs.order_by("-vote_total", "-created_at")
            return qs
        return qs

    def get_object(self):
        obj = super().get_object()
        user = self.request.user
        content = obj.content
        if not access.can_access_content_qa(user, content):
            raise PermissionDenied("You do not have access to this lesson's discussion.")
        if obj.is_hidden and not access.can_moderate(user, content.module.course.institution_id) \
                and obj.author_id != user.id:
            from django.http import Http404
            raise Http404
        self._content = content
        return obj

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        user = self.request.user
        if not user.is_authenticated:
            return ctx
        ctx["question_votes"] = set(QuestionVote.objects.filter(user=user).values_list("question_id", flat=True))
        ctx["answer_votes"] = set(AnswerVote.objects.filter(user=user).values_list("answer_id", flat=True))
        content = getattr(self, "_content", None)
        if content is not None:
            course = content.module.course
            ctx["moderator"] = access.can_moderate(user, course.institution_id)
            ctx["course_staff"] = access.is_course_staff(user, course)
        return ctx

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset()  # sets self._content
        page = self.paginate_queryset(qs)
        ser = self.get_serializer(page if page is not None else qs, many=True)
        if page is not None:
            return self.get_paginated_response(ser.data)
        return Response(ser.data)

    def perform_create(self, serializer):
        content = serializer.validated_data["content"]
        content = _get_content(content.pk)
        if not access.can_access_content_qa(self.request.user, content):
            raise PermissionDenied("You do not have access to this lesson's discussion.")
        self._content = content
        serializer.save(author=self.request.user)

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        self.perform_create(ser)
        q = self._base_qs().get(pk=ser.instance.pk)
        return Response(self.get_serializer(q).data, status=status.HTTP_201_CREATED)

    def perform_update(self, serializer):
        if serializer.instance.author_id != self.request.user.id:
            raise PermissionDenied("You can only edit your own question.")
        serializer.validated_data.pop("content", None)
        serializer.save()

    def perform_destroy(self, instance):
        user = self.request.user
        if instance.author_id != user.id and not access.can_moderate(
            user, instance.content.module.course.institution_id
        ):
            raise PermissionDenied("You can only delete your own question.")
        instance.delete()

    def _fresh(self, pk):
        return Response(self.get_serializer(self._base_qs().get(pk=pk)).data)

    @action(detail=True, methods=["post"])
    def upvote(self, request, pk=None):
        """Toggle the caller's upvote."""
        q = self.get_object()
        vote = QuestionVote.objects.filter(question=q, user=request.user).first()
        if vote:
            vote.delete()
        else:
            try:
                with transaction.atomic():
                    QuestionVote.objects.create(question=q, user=request.user)
            except IntegrityError:
                pass
        return self._fresh(q.pk)

    @action(detail=True, methods=["post"])
    def accept(self, request, pk=None):
        """{"answer": id} to accept, {"answer": null} to clear. Asker or course staff."""
        q = self.get_object()
        user = request.user
        if q.author_id != user.id and not access.is_course_staff(user, q.content.module.course):
            raise PermissionDenied("Only the asker or course staff can accept an answer.")
        answer_id = request.data.get("answer")
        if answer_id in (None, ""):
            q.accepted_answer = None
        else:
            q.accepted_answer = get_object_or_404(LessonAnswer, pk=answer_id, question=q)
        q.save(update_fields=["accepted_answer", "updated_at"])
        return self._fresh(q.pk)

    @action(detail=True, methods=["post"])
    def hide(self, request, pk=None):
        q = self.get_object()
        if not access.can_moderate(request.user, q.content.module.course.institution_id):
            raise PermissionDenied("You cannot moderate this discussion.")
        q.is_hidden = _truthy(request.data.get("hidden", True))
        q.save(update_fields=["is_hidden", "updated_at"])
        return self._fresh(q.pk)


class LessonAnswerViewSet(
    mixins.CreateModelMixin, mixins.UpdateModelMixin, mixins.DestroyModelMixin,
    mixins.RetrieveModelMixin, viewsets.GenericViewSet,
):
    serializer_class = LessonAnswerSerializer

    def get_queryset(self):
        return LessonAnswer.objects.select_related(
            "author", "question", "question__content__module__course"
        ).annotate(vote_total=Count("votes", distinct=True))

    def get_object(self):
        obj = super().get_object()
        user = self.request.user
        content = obj.question.content
        if not access.can_access_content_qa(user, content):
            raise PermissionDenied("You do not have access to this lesson's discussion.")
        course = content.module.course
        if (obj.is_hidden or obj.question.is_hidden) and obj.author_id != user.id \
                and not access.can_moderate(user, course.institution_id):
            from django.http import Http404
            raise Http404
        return obj

    def perform_create(self, serializer):
        user = self.request.user
        question = serializer.validated_data["question"]
        content = _get_content(question.content_id)
        course = content.module.course
        if not access.can_access_content_qa(user, content):
            raise PermissionDenied("You do not have access to this lesson's discussion.")
        if question.is_hidden and not access.can_moderate(user, course.institution_id):
            raise ValidationError({"question": "This question is hidden."})
        answer = serializer.save(author=user, author_is_staff=access.is_course_staff(user, course))
        if question.author_id != user.id:
            notify(
                [question.author], kind="qa_reply",
                title=f"New answer: {question.title}"[:200],
                body=answer.body[:300],
                link=f"/course-content?courseId={course.pk}&lesson={content.pk}&question={question.pk}",
                data={"question_id": question.pk, "answer_id": answer.pk, "content_id": content.pk,
                      "course_id": course.pk},
                email=True,
            )

    def perform_update(self, serializer):
        if serializer.instance.author_id != self.request.user.id:
            raise PermissionDenied("You can only edit your own answer.")
        serializer.validated_data.pop("question", None)
        serializer.save()

    def perform_destroy(self, instance):
        user = self.request.user
        if instance.author_id != user.id and not access.can_moderate(
            user, instance.question.content.module.course.institution_id
        ):
            raise PermissionDenied("You can only delete your own answer.")
        instance.delete()

    def _fresh(self, pk):
        ctx = self.get_serializer_context()
        ctx["answer_votes"] = set(
            AnswerVote.objects.filter(user=self.request.user).values_list("answer_id", flat=True)
        )
        return Response(LessonAnswerSerializer(self.get_queryset().get(pk=pk), context=ctx).data)

    @action(detail=True, methods=["post"])
    def upvote(self, request, pk=None):
        a = self.get_object()
        vote = AnswerVote.objects.filter(answer=a, user=request.user).first()
        if vote:
            vote.delete()
        else:
            try:
                with transaction.atomic():
                    AnswerVote.objects.create(answer=a, user=request.user)
            except IntegrityError:
                pass
        return self._fresh(a.pk)

    @action(detail=True, methods=["post"])
    def hide(self, request, pk=None):
        a = self.get_object()
        if not access.can_moderate(request.user, a.question.content.module.course.institution_id):
            raise PermissionDenied("You cannot moderate this discussion.")
        a.is_hidden = _truthy(request.data.get("hidden", True))
        a.save(update_fields=["is_hidden", "updated_at"])
        return self._fresh(a.pk)


# =============================================================== reviews

class CourseReviewViewSet(viewsets.ModelViewSet):
    """
    Public: list (?course=<id> required) + summary. Enrolled (active/completed)
    students write one review per course. Moderators (REVIEWS_MODERATE) hide.
    """

    serializer_class = CourseReviewSerializer

    def get_permissions(self):
        if self.action in ("list", "summary", "retrieve"):
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated()]

    def _course(self):
        from academics.models import Course

        return get_object_or_404(Course, pk=_int_param(self.request, "course"))

    def get_queryset(self):
        qs = CourseReview.objects.select_related("student", "course")
        user = self.request.user
        if self.action == "list":
            course = self._course()
            qs = qs.filter(course=course)
            moderator = user.is_authenticated and access.can_moderate(user, course.institution_id)
            if not (moderator and _truthy(self.request.query_params.get("include_hidden", ""))):
                qs = qs.filter(is_hidden=False)
            rating = self.request.query_params.get("rating")
            if rating and rating.isdigit():
                qs = qs.filter(rating=int(rating))
            return qs
        if self.action == "retrieve" and not user.is_authenticated:
            return qs.filter(is_hidden=False)
        return qs

    @action(detail=False, methods=["get"])
    def summary(self, request):
        course = self._course()
        qs = CourseReview.objects.filter(course=course, is_hidden=False)
        agg = qs.aggregate(avg=Avg("rating"), count=Count("id"))
        dist = {str(i): 0 for i in range(1, 6)}
        for row in qs.values("rating").annotate(n=Count("id")):
            dist[str(row["rating"])] = row["n"]
        return Response({
            "course": course.pk,
            "average": round(float(agg["avg"]), 2) if agg["avg"] is not None else None,
            "count": agg["count"],
            "distribution": dist,
        })

    @action(detail=False, methods=["get"])
    def mine(self, request):
        """Eligibility + the caller's own review for ?course=<id>."""
        course = self._course()
        mine = CourseReview.objects.filter(course=course, student=request.user).first()
        return Response({
            "can_review": access.enrolled_in_course(request.user, course.pk),
            "can_moderate": access.can_moderate(request.user, course.institution_id),
            "review": CourseReviewSerializer(mine, context={"request": request}).data if mine else None,
        })

    def perform_create(self, serializer):
        user = self.request.user
        course = serializer.validated_data["course"]
        if not access.enrolled_in_course(user, course.pk):
            raise PermissionDenied("Only enrolled students can review this course.")
        if CourseReview.objects.filter(course=course, student=user).exists():
            raise ValidationError({"course": "You have already reviewed this course."})
        serializer.save(student=user)

    def perform_update(self, serializer):
        if serializer.instance.student_id != self.request.user.id:
            raise PermissionDenied("You can only edit your own review.")
        serializer.validated_data.pop("course", None)
        serializer.save()

    def perform_destroy(self, instance):
        user = self.request.user
        if instance.student_id != user.id and not access.can_moderate(user, instance.course.institution_id):
            raise PermissionDenied("You can only delete your own review.")
        instance.delete()

    @action(detail=True, methods=["post"])
    def hide(self, request, pk=None):
        review = self.get_object()
        if not access.can_moderate(request.user, review.course.institution_id):
            raise PermissionDenied("You cannot moderate reviews for this course.")
        review.is_hidden = _truthy(request.data.get("hidden", True))
        review.save(update_fields=["is_hidden", "updated_at"])
        return Response(self.get_serializer(review).data)
