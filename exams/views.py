from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import HasPermissionCode
from accounts.scoping import is_platform_admin
from analytics.audit import log_action
from engagement.services import notify
from files.models import FileUpload

from . import services
from .models import (
    Exam, ExamAnswer, ExamAttempt, ExamSection, Question, QuestionBank, QuestionOption,
)
from .serializers import (
    AnswersInputSerializer, AttemptListSerializer, ExamDetailSerializer, ExamSectionSerializer,
    ExamSerializer, GradeSerializer, QuestionBankSerializer, QuestionSerializer,
    answer_payload, attachment_info, public_question,
)

READ_CODES = [services.AUTHOR_PERMISSION, services.GRADE_PERMISSION]
AUTHOR_PERMISSIONS = {
    "GET": READ_CODES, "HEAD": READ_CODES, "OPTIONS": READ_CODES,
    "POST": services.AUTHOR_PERMISSION, "PUT": services.AUTHOR_PERMISSION,
    "PATCH": services.AUTHOR_PERMISSION, "DELETE": services.AUTHOR_PERMISSION,
}
GRADER_PERMISSIONS = {m: READ_CODES for m in ("GET", "HEAD", "OPTIONS", "POST", "PATCH")}
LEARNER_PERMISSIONS = {m: "LEARNER_ACCESS" for m in ("GET", "HEAD", "OPTIONS", "POST", "PATCH")}


def _bool_param(value):
    if value is None:
        return None
    return str(value).lower() in ("1", "true", "yes")


def _enrolled_students(exam):
    from accounts.models import User
    return list(User.objects.filter(
        course_enrollments__course_offering_id=exam.course_offering_id,
        course_enrollments__status__in=services.ACTIVE_ENROLLMENT,
        is_active=True,
    ).distinct())


# ---------------------------------------------------------------------------
# Authoring
# ---------------------------------------------------------------------------

class ExamViewSet(viewsets.ModelViewSet):
    """
    /api/exams/exams/  staff authoring.
    Filters: ?course_offering=&status=&search=
    """
    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permissions = AUTHOR_PERMISSIONS

    def get_queryset(self):
        qs = services.staff_exam_queryset(self.request.user).annotate(
            question_count=Count("questions", distinct=True)
        )
        params = self.request.query_params
        if params.get("course_offering"):
            qs = qs.filter(course_offering_id=params["course_offering"])
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        if params.get("search"):
            qs = qs.filter(Q(title__icontains=params["search"]) | Q(course_offering__course__title__icontains=params["search"]))
        return qs.order_by("-created_at")

    def get_serializer_class(self):
        return ExamDetailSerializer if self.action == "retrieve" else ExamSerializer

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        return ctx

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        items = page if page is not None else list(queryset)
        ctx = self.get_serializer_context()
        ctx["attempt_counts"] = services.attempt_counts([e.pk for e in items])
        data = ExamSerializer(items, many=True, context=ctx).data
        return self.get_paginated_response(data) if page is not None else Response(data)

    def retrieve(self, request, *args, **kwargs):
        exam = self.get_object()
        services.expire_overdue(exam.attempts.all())
        exam = Exam.objects.prefetch_related("sections", "questions__options").get(pk=exam.pk)
        return Response(ExamDetailSerializer(exam, context=self.get_serializer_context()).data)

    def _author_object(self):
        exam = self.get_object()
        if not services.can_author(self.request.user, exam):
            raise PermissionDenied("You cannot manage this exam.")
        return exam

    def perform_create(self, serializer):
        offering = serializer.validated_data["course_offering"]
        exam = serializer.save(institution_id=offering.institution_id, created_by=self.request.user)
        log_action(self.request.user, "exam.create", exam, summary=exam.title, request=self.request)

    def perform_update(self, serializer):
        if not services.can_author(self.request.user, serializer.instance):
            raise PermissionDenied("You cannot manage this exam.")
        exam = serializer.save()
        services.recompute_total(exam)

    def perform_destroy(self, instance):
        if not services.can_author(self.request.user, instance):
            raise PermissionDenied("You cannot manage this exam.")
        if instance.attempts.exclude(status=ExamAttempt.STATUS_IN_PROGRESS).exists() \
                and instance.status != Exam.STATUS_DRAFT:
            raise ValidationError("Close the exam instead: it already has submissions.")
        log_action(self.request.user, "exam.delete", instance, summary=instance.title, request=self.request)
        instance.delete()

    @action(detail=True, methods=["post"])
    def publish(self, request, pk=None):
        exam = self._author_object()
        count = exam.questions.count()
        if count == 0:
            raise ValidationError("Add at least one question before publishing.")
        # Drafts may hold blank prompts/options while being written; never publish them.
        if exam.questions.filter(prompt__regex=r"^\s*$").exists():
            raise ValidationError("Every question needs a prompt before publishing.")
        choice_qs = exam.questions.filter(type__in=services.CHOICE_TYPES)
        if QuestionOption.objects.filter(question__in=choice_qs, text__regex=r"^\s*$").exists():
            raise ValidationError("Fill in or remove empty answer options before publishing.")
        if choice_qs.exclude(options__is_correct=True).exists():
            raise ValidationError("Mark the correct answer for every choice question before publishing.")
        if exam.questions_per_attempt and exam.questions_per_attempt > count:
            raise ValidationError({"questions_per_attempt": "More than the number of questions."})
        if exam.closes_at and exam.closes_at <= timezone.now():
            raise ValidationError({"closes_at": "The closing time has already passed."})
        was = exam.status
        exam.status = Exam.STATUS_PUBLISHED
        exam.save(update_fields=["status", "updated_at"])
        services.recompute_total(exam)
        log_action(request.user, "exam.publish", exam, summary=exam.title,
                   changes={"status": [was, exam.status]}, request=request)
        if was == Exam.STATUS_DRAFT:
            notify(
                _enrolled_students(exam), "exam_published", f"New exam: {exam.title}",
                body=exam.description[:300], link=f"/exams/{exam.pk}",
                data={"exam_id": exam.pk}, email=True,
            )
        return Response(ExamSerializer(exam, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"])
    def unpublish(self, request, pk=None):
        exam = self._author_object()
        if exam.attempts.exists():
            raise ValidationError("Students have already started; close the exam instead.")
        exam.status = Exam.STATUS_DRAFT
        exam.save(update_fields=["status", "updated_at"])
        log_action(request.user, "exam.unpublish", exam, summary=exam.title, request=request)
        return Response(ExamSerializer(exam, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"])
    def close(self, request, pk=None):
        exam = self._author_object()
        was = exam.status
        exam.status = Exam.STATUS_CLOSED
        exam.save(update_fields=["status", "updated_at"])
        # End any running attempts now.
        for attempt in exam.attempts.filter(status=ExamAttempt.STATUS_IN_PROGRESS):
            services.submit_attempt(attempt, auto=True)
        log_action(request.user, "exam.close", exam, summary=exam.title,
                   changes={"status": [was, exam.status]}, request=request)
        return Response(ExamSerializer(exam, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"])
    def reopen(self, request, pk=None):
        exam = self._author_object()
        if exam.status != Exam.STATUS_CLOSED:
            raise ValidationError("Only a closed exam can be reopened.")
        exam.status = Exam.STATUS_PUBLISHED
        exam.save(update_fields=["status", "updated_at"])
        log_action(request.user, "exam.reopen", exam, summary=exam.title, request=request)
        return Response(ExamSerializer(exam, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"], url_path="release-results")
    def release_results(self, request, pk=None):
        exam = self.get_object()
        if not services.can_grade(request.user, exam):
            raise PermissionDenied("You cannot release results for this exam.")
        exam.results_published = True
        exam.save(update_fields=["results_published", "updated_at"])
        log_action(request.user, "exam.release_results", exam, summary=exam.title, request=request)
        students = list({a.student for a in exam.attempts.filter(
            status=ExamAttempt.STATUS_GRADED).select_related("student")})
        notify(
            students, "result_published", f"Results released: {exam.title}",
            link=f"/exams/{exam.pk}/result", data={"exam_id": exam.pk}, email=True,
        )
        return Response(ExamSerializer(exam, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"], url_path="hide-results")
    def hide_results(self, request, pk=None):
        exam = self.get_object()
        if not services.can_grade(request.user, exam):
            raise PermissionDenied("You cannot change results for this exam.")
        exam.results_published = False
        exam.save(update_fields=["results_published", "updated_at"])
        log_action(request.user, "exam.hide_results", exam, summary=exam.title, request=request)
        return Response(ExamSerializer(exam, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"])
    def duplicate(self, request, pk=None):
        exam = self._author_object()
        clone = services.duplicate_exam(exam, request.user)
        log_action(request.user, "exam.duplicate", clone, summary=f"from #{exam.pk}", request=request)
        return Response(ExamSerializer(clone, context=self.get_serializer_context()).data,
                        status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="share-link")
    def share_link(self, request, pk=None):
        exam = self._author_object()
        if not exam.share_token or _bool_param(request.data.get("regenerate")):
            exam.share_token = services.new_share_token()
            exam.save(update_fields=["share_token", "updated_at"])
        return Response({"share_token": exam.share_token, "path": f"/exams/share/{exam.share_token}"})

    @action(detail=True, methods=["post"], url_path="recompute-total")
    def recompute_total(self, request, pk=None):
        exam = self._author_object()
        return Response({"total_marks": services.recompute_total(exam)})

    @action(detail=True, methods=["post"])
    def reorder(self, request, pk=None):
        """Body: {"sections": [id, ...], "questions": [{"id": 1, "section": null}, ...]} in display order."""
        exam = self._author_object()
        section_ids = request.data.get("sections") or []
        question_rows = request.data.get("questions") or []
        own_sections = set(exam.sections.values_list("pk", flat=True))
        own_questions = set(exam.questions.values_list("pk", flat=True))
        with transaction.atomic():
            for index, sid in enumerate(section_ids):
                if sid not in own_sections:
                    raise ValidationError({"sections": f"Unknown section {sid}."})
                ExamSection.objects.filter(pk=sid).update(order=index)
            for index, row in enumerate(question_rows):
                qid = row.get("id") if isinstance(row, dict) else row
                if qid not in own_questions:
                    raise ValidationError({"questions": f"Unknown question {qid}."})
                fields = {"order": index}
                if isinstance(row, dict) and "section" in row:
                    sid = row["section"]
                    if sid is not None and sid not in own_sections:
                        raise ValidationError({"questions": f"Unknown section {sid}."})
                    fields["section_id"] = sid
                Question.objects.filter(pk=qid).update(**fields)
        return Response({"ok": True})

    @action(detail=True, methods=["post"], url_path="import-questions")
    def import_questions(self, request, pk=None):
        """Body: {"question_ids": [...]} or {"bank": id} (all), optional "section"."""
        exam = self._author_object()
        banks = QuestionBank.objects.all()
        if not is_platform_admin(request.user):
            banks = banks.filter(institution_id=exam.institution_id)
        source = Question.objects.filter(bank__in=banks).prefetch_related("options")
        ids = request.data.get("question_ids")
        if ids:
            source = source.filter(pk__in=ids)
        elif request.data.get("bank"):
            source = source.filter(bank_id=request.data["bank"])
        else:
            raise ValidationError("Choose a bank or questions to import.")
        section = None
        if request.data.get("section"):
            section = get_object_or_404(ExamSection, pk=request.data["section"], exam=exam)
        order = services.next_question_order(exam=exam)
        created = []
        with transaction.atomic():
            for q in source.order_by("order", "id"):
                created.append(services.copy_question(q, exam=exam, section=section, order=order))
                order += 1
            services.recompute_total(exam)
        if not created:
            raise ValidationError("No questions found to import.")
        return Response(QuestionSerializer(created, many=True).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def analytics(self, request, pk=None):
        exam = self.get_object()
        services.expire_overdue(exam.attempts.all())
        return Response(services.exam_analytics(exam))


class ExamSectionViewSet(viewsets.ModelViewSet):
    """/api/exams/sections/?exam="""
    serializer_class = ExamSectionSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permissions = AUTHOR_PERMISSIONS
    pagination_class = None

    def get_queryset(self):
        qs = ExamSection.objects.filter(exam__in=services.staff_exam_queryset(self.request.user))
        if self.request.query_params.get("exam"):
            qs = qs.filter(exam_id=self.request.query_params["exam"])
        return qs

    def perform_destroy(self, instance):
        if not services.can_author(self.request.user, instance.exam):
            raise PermissionDenied("You cannot manage this exam.")
        instance.delete()  # questions keep living (section set to null)


class QuestionViewSet(viewsets.ModelViewSet):
    """/api/exams/questions/?exam=  or ?bank="""
    serializer_class = QuestionSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permissions = AUTHOR_PERMISSIONS
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        banks = QuestionBank.objects.all()
        if not is_platform_admin(user):
            banks = banks.filter(institution_id=user.institution_id) if user.institution_id else banks.none()
        qs = Question.objects.filter(
            Q(exam__in=services.staff_exam_queryset(user)) | Q(bank__in=banks)
        ).prefetch_related("options")
        params = self.request.query_params
        if params.get("exam"):
            qs = qs.filter(exam_id=params["exam"])
        if params.get("bank"):
            qs = qs.filter(bank_id=params["bank"])
        if params.get("search"):
            qs = qs.filter(prompt__icontains=params["search"])
        return qs

    def perform_destroy(self, instance):
        exam = instance.exam
        if exam is not None and not services.can_author(self.request.user, exam):
            raise PermissionDenied("You cannot manage this exam.")
        instance.delete()
        if exam is not None:
            services.recompute_total(exam)

    @action(detail=True, methods=["post"])
    def duplicate(self, request, pk=None):
        source = self.get_object()
        if source.exam is not None and not services.can_author(request.user, source.exam):
            raise PermissionDenied("You cannot manage this exam.")
        with transaction.atomic():
            siblings = Question.objects.filter(exam=source.exam, bank=source.bank, order__gt=source.order)
            for q in siblings:
                Question.objects.filter(pk=q.pk).update(order=q.order + 1)
            clone = services.copy_question(
                source, exam=source.exam, bank=source.bank, section=source.section, order=source.order + 1
            )
            if clone.exam_id:
                services.recompute_total(clone.exam)
        return Response(QuestionSerializer(clone).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="copy-to-bank")
    def copy_to_bank(self, request, pk=None):
        source = self.get_object()
        bank = get_object_or_404(QuestionBank, pk=request.data.get("bank"))
        if not is_platform_admin(request.user) and bank.institution_id != request.user.institution_id:
            raise PermissionDenied("This bank belongs to another institution.")
        clone = services.copy_question(source, bank=bank, order=services.next_question_order(bank=bank))
        return Response(QuestionSerializer(clone).data, status=status.HTTP_201_CREATED)


class QuestionBankViewSet(viewsets.ModelViewSet):
    """/api/exams/banks/"""
    serializer_class = QuestionBankSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permissions = AUTHOR_PERMISSIONS

    def get_queryset(self):
        user = self.request.user
        qs = QuestionBank.objects.select_related("course").annotate(question_count=Count("questions"))
        if not is_platform_admin(user):
            if not user.institution_id:
                return qs.none()
            qs = qs.filter(institution_id=user.institution_id)
        if self.request.query_params.get("course"):
            qs = qs.filter(course_id=self.request.query_params["course"])
        if self.request.query_params.get("search"):
            qs = qs.filter(name__icontains=self.request.query_params["search"])
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        institution_id = user.institution_id
        if institution_id is None:
            course = serializer.validated_data.get("course")
            institution_id = getattr(course, "institution_id", None)
        if institution_id is None:
            raise ValidationError("Choose a course for this bank.")
        serializer.save(institution_id=institution_id, created_by=user)


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

class AttemptGradingViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """
    /api/exams/attempts/  staff view of attempts.
    Filters: ?exam=&status=&needs_review=&student=&search=
    """
    serializer_class = AttemptListSerializer
    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permissions = GRADER_PERMISSIONS

    def get_queryset(self):
        qs = ExamAttempt.objects.filter(
            exam__in=services.staff_exam_queryset(self.request.user)
        ).select_related("student", "exam").annotate(
            ungraded_count=Count("answers", filter=Q(answers__needs_review=True))
        )
        p = self.request.query_params
        if p.get("exam"):
            qs = qs.filter(exam_id=p["exam"])
        if p.get("status"):
            qs = qs.filter(status__in=p["status"].split(","))
        nr = _bool_param(p.get("needs_review"))
        if nr is not None:
            qs = qs.filter(needs_review=nr)
        if _bool_param(p.get("graded")):
            qs = qs.filter(status=ExamAttempt.STATUS_GRADED)
        if p.get("student"):
            qs = qs.filter(student_id=p["student"])
        if p.get("search"):
            qs = qs.filter(Q(student__full_name__icontains=p["search"]) | Q(student__username__icontains=p["search"]))
        return qs.order_by("student__full_name", "student_id", "attempt_number")

    def list(self, request, *args, **kwargs):
        if request.query_params.get("exam"):
            services.expire_overdue(ExamAttempt.objects.filter(exam_id=request.query_params["exam"]))
        return super().list(request, *args, **kwargs)

    def _detail(self, attempt):
        attempt = ExamAttempt.objects.select_related("student", "exam", "graded_by").get(pk=attempt.pk)
        layout_ids = list((attempt.layout or {}).get("questions") or [])
        questions = {
            q.pk: q for q in Question.objects.filter(pk__in=layout_ids).prefetch_related("options")
        }
        answers = {
            a.question_id: a for a in attempt.answers.prefetch_related("selected_options")
        }
        all_files = [fid for a in answers.values() for fid in (a.attachment_ids or [])]
        files = attachment_info(all_files)
        sections = {s.pk: {"id": s.pk, "title": s.title} for s in attempt.exam.sections.all()}
        items = []
        for qid in layout_ids:
            q = questions.get(qid)
            if q is None:
                continue
            a = answers.get(qid)
            items.append({
                "question": public_question(q, include_key=True),
                "section": sections.get(q.section_id),
                "answer": (
                    {**answer_payload(a, include_marks=True),
                     "manually_graded": a.manually_graded,
                     "attachments": [files[f] for f in (a.attachment_ids or []) if f in files]}
                    if a else None
                ),
            })
        # Neighbours for J/K navigation (same ordering as the list).
        order = list(
            ExamAttempt.objects.filter(exam=attempt.exam)
            .exclude(status=ExamAttempt.STATUS_IN_PROGRESS)
            .order_by("student__full_name", "student_id", "attempt_number")
            .values_list("pk", "needs_review")
        )
        ids = [pk for pk, _ in order]
        prev_id = next_id = next_ungraded = None
        if attempt.pk in ids:
            i = ids.index(attempt.pk)
            prev_id = ids[i - 1] if i > 0 else None
            next_id = ids[i + 1] if i + 1 < len(ids) else None
            rotated = order[i + 1:] + order[:i]
        else:
            rotated = order
        next_ungraded = next((pk for pk, nr in rotated if nr), None)
        data = AttemptListSerializer(attempt).data
        data.update({
            "feedback": attempt.feedback,
            "graded_by": getattr(attempt.graded_by, "full_name", None),
            "exam_detail": {
                "id": attempt.exam.pk, "title": attempt.exam.title,
                "total_marks": attempt.exam.total_marks, "pass_marks": attempt.exam.pass_marks,
                "results_published": attempt.exam.results_published,
                "results_visibility": attempt.exam.results_visibility,
            },
            "items": items,
            "navigation": {
                "prev": prev_id, "next": next_id, "next_ungraded": next_ungraded,
                "position": (ids.index(attempt.pk) + 1) if attempt.pk in ids else None,
                "total": len(ids),
            },
        })
        return data

    def retrieve(self, request, *args, **kwargs):
        attempt = self.get_object()
        services.expire_attempts([attempt])
        return Response(self._detail(attempt))

    def _grader_object(self):
        attempt = self.get_object()
        if not services.can_grade(self.request.user, attempt.exam):
            raise PermissionDenied("You cannot grade this exam.")
        if attempt.status == ExamAttempt.STATUS_IN_PROGRESS:
            services.expire_attempts([attempt])
            attempt.refresh_from_db()
            if attempt.status == ExamAttempt.STATUS_IN_PROGRESS:
                raise ValidationError("This attempt is still in progress.")
        return attempt

    @action(detail=True, methods=["post"])
    def grade(self, request, pk=None):
        """Body: {"answers": [{"id", "marks_awarded", "feedback"}], "feedback": "..."}"""
        attempt = self._grader_object()
        ser = GradeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        rows = ser.validated_data.get("answers") or []
        answers = {a.pk: a for a in attempt.answers.select_related("question")}
        changes = {}
        with transaction.atomic():
            for row in rows:
                answer = answers.get(row["id"])
                if answer is None:
                    raise ValidationError({"answers": f"Answer {row['id']} is not part of this attempt."})
                q = answer.question
                marks = row["marks_awarded"]
                if marks is None:
                    # Reset to the automatic grade.
                    answer.manually_graded = False
                    services.grade_answer(answer, q)
                else:
                    low = -(q.negative_marks or Decimal("0"))
                    if marks > q.marks or marks < low:
                        raise ValidationError(
                            {"answers": f"Marks for question {q.pk} must be between {low} and {q.marks}."}
                        )
                    changes[answer.pk] = [str(answer.marks_awarded), str(marks)]
                    answer.marks_awarded = marks
                    answer.manually_graded = True
                    answer.needs_review = False
                    answer.is_correct = marks >= q.marks if q.marks else None
                if "feedback" in row:
                    answer.feedback = row["feedback"]
                answer.save()
            if "feedback" in ser.validated_data:
                attempt.feedback = ser.validated_data["feedback"]
            was = attempt.status
            services.recompute_attempt_score(attempt, save=False)
            if attempt.status == ExamAttempt.STATUS_GRADED:
                attempt.graded_by = request.user
                attempt.graded_at = timezone.now()
            attempt.save()
        log_action(request.user, "exam.grade", attempt.exam,
                   summary=f"Attempt #{attempt.pk} ({attempt.student.full_name})",
                   changes={"answers": changes, "score": str(attempt.score)}, request=request)
        if was != ExamAttempt.STATUS_GRADED and attempt.status == ExamAttempt.STATUS_GRADED \
                and services.results_visible(attempt.exam):
            notify(attempt.student, "exam_graded", f"Graded: {attempt.exam.title}",
                   link=f"/exams/{attempt.exam_id}/result", data={"exam_id": attempt.exam_id})
        return Response(self._detail(attempt))

    @action(detail=True, methods=["post"])
    def finalize(self, request, pk=None):
        """Body: {"feedback": "...", "force": false}. `force` scores unreviewed answers as 0."""
        attempt = self._grader_object()
        force = _bool_param(request.data.get("force"))
        pending = attempt.answers.filter(needs_review=True)
        if pending.exists() and not force:
            raise ValidationError({"detail": "Some answers still need review.", "pending": pending.count()})
        with transaction.atomic():
            for answer in pending:
                answer.marks_awarded = Decimal("0")
                answer.needs_review = False
                answer.manually_graded = True
                answer.is_correct = False
                answer.save()
            if "feedback" in request.data:
                attempt.feedback = str(request.data.get("feedback") or "")[:5000]
            was = attempt.status
            services.recompute_attempt_score(attempt, save=False)
            attempt.graded_by = request.user
            attempt.graded_at = timezone.now()
            attempt.save()
        log_action(request.user, "exam.finalize", attempt.exam,
                   summary=f"Attempt #{attempt.pk} ({attempt.student.full_name}) = {attempt.score}",
                   request=request)
        if was != ExamAttempt.STATUS_GRADED and services.results_visible(attempt.exam):
            notify(attempt.student, "exam_graded", f"Graded: {attempt.exam.title}",
                   link=f"/exams/{attempt.exam_id}/result", data={"exam_id": attempt.exam_id})
        return Response(self._detail(attempt))


# ---------------------------------------------------------------------------
# Student
# ---------------------------------------------------------------------------

def _student_exam_summary(exam, attempts, now):
    attempts = sorted(attempts, key=lambda a: a.attempt_number)
    used = len(attempts)
    latest = attempts[-1] if attempts else None
    current = next((a for a in attempts if a.status == ExamAttempt.STATUS_IN_PROGRESS), None)
    visible = latest is not None and services.attempt_result_visible(latest, now)
    return {
        "id": exam.pk,
        "title": exam.title,
        "description": exam.description,
        "instructions": exam.instructions,
        "course_title": exam.course_offering.course.title,
        "course_code": exam.course_offering.course.code,
        "course_offering": exam.course_offering_id,
        "opens_at": exam.opens_at,
        "closes_at": exam.closes_at,
        "duration_minutes": exam.duration_minutes,
        "max_attempts": exam.max_attempts,
        "attempts_used": used,
        "attempts_left": max(exam.max_attempts - used, 0),
        "total_marks": exam.total_marks,
        "pass_marks": exam.pass_marks,
        "question_count": (
            min(exam.questions_per_attempt, exam.question_count)
            if exam.questions_per_attempt and hasattr(exam, "question_count")
            else getattr(exam, "question_count", None)
        ),
        "results_visibility": exam.results_visibility,
        "state": services.student_state(exam, attempts, now),
        "current_attempt": current.pk if current else None,
        "current_deadline": current.deadline_at if current else None,
        "latest_attempt": latest.pk if latest else None,
        "latest_status": latest.status if latest else None,
        "score": latest.score if visible else None,
        "max_score": latest.max_score if latest else None,
        "result_visible": visible,
        "server_now": now,
    }


class StudentExamViewSet(viewsets.ReadOnlyModelViewSet):
    """
    /api/exams/my-exams/              exams of my offerings with a computed state
    /api/exams/my-exams/{id}/         intro
    /api/exams/my-exams/{id}/start/   POST start or resume
    /api/exams/my-exams/{id}/result/  my result(s)
    /api/exams/my-exams/share/{token}/  resolve a share link
    """
    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permissions = LEARNER_PERMISSIONS
    pagination_class = None

    def get_queryset(self):
        qs = services.student_exam_queryset(self.request.user).annotate(
            question_count=Count("questions", distinct=True)
        )
        if self.request.query_params.get("course_offering"):
            qs = qs.filter(course_offering_id=self.request.query_params["course_offering"])
        return qs

    def _attempts(self, exams):
        user = self.request.user
        attempts = list(ExamAttempt.objects.filter(exam__in=exams, student=user).select_related("exam"))
        if services.expire_attempts(attempts):
            attempts = list(ExamAttempt.objects.filter(exam__in=exams, student=user).select_related("exam"))
        by_exam = {}
        for a in attempts:
            by_exam.setdefault(a.exam_id, []).append(a)
        return by_exam

    def list(self, request, *args, **kwargs):
        exams = list(self.get_queryset())
        by_exam = self._attempts(exams)
        now = timezone.now()
        return Response([_student_exam_summary(e, by_exam.get(e.pk, []), now) for e in exams])

    def retrieve(self, request, *args, **kwargs):
        exam = self.get_object()
        by_exam = self._attempts([exam])
        now = timezone.now()
        data = _student_exam_summary(exam, by_exam.get(exam.pk, []), now)
        data["attempts"] = [
            {
                "id": a.pk, "attempt_number": a.attempt_number, "status": a.status,
                "started_at": a.started_at, "submitted_at": a.submitted_at,
                "auto_submitted": a.auto_submitted,
                "score": a.score if services.attempt_result_visible(a, now) else None,
                "max_score": a.max_score,
            }
            for a in sorted(by_exam.get(exam.pk, []), key=lambda a: a.attempt_number)
        ]
        return Response(data)

    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        exam = self.get_object()
        try:
            attempt, created = services.start_attempt(exam, request.user)
        except services.ExamError as exc:
            return Response({"detail": exc.message, "code": exc.code}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {"attempt_id": attempt.pk, "created": created},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @action(detail=True, methods=["get"])
    def result(self, request, pk=None):
        exam = self.get_object()
        attempts = sorted(self._attempts([exam]).get(exam.pk, []), key=lambda a: a.attempt_number)
        done = [a for a in attempts if a.status != ExamAttempt.STATUS_IN_PROGRESS]
        if not done:
            return Response({"detail": "You have not submitted this exam."}, status=status.HTTP_404_NOT_FOUND)
        attempt_id = request.query_params.get("attempt")
        attempt = next((a for a in done if str(a.pk) == str(attempt_id)), None) if attempt_id else done[-1]
        if attempt is None:
            return Response({"detail": "Attempt not found."}, status=status.HTTP_404_NOT_FOUND)
        payload = attempt_payload(attempt)
        payload["attempts"] = [
            {"id": a.pk, "attempt_number": a.attempt_number, "status": a.status,
             "submitted_at": a.submitted_at,
             "score": a.score if services.attempt_result_visible(a) else None,
             "max_score": a.max_score}
            for a in done
        ]
        return Response(payload)

    @action(detail=False, methods=["get"], url_path=r"share/(?P<token>[\w-]+)")
    def share(self, request, token=None):
        exam = self.get_queryset().filter(share_token=token).first()
        if exam is None:
            return Response({"detail": "Exam not found or you are not enrolled."},
                            status=status.HTTP_404_NOT_FOUND)
        return Response({"exam_id": exam.pk, "title": exam.title})


def attempt_payload(attempt, now=None):
    """Attempt for the student: questions without keys; marks/keys only when released."""
    now = now or timezone.now()
    exam = attempt.exam
    layout = attempt.layout or {}
    qids = list(layout.get("questions") or [])
    option_layout = layout.get("options") or {}
    questions = {q.pk: q for q in Question.objects.filter(pk__in=qids).prefetch_related("options")}
    answers = {a.question_id: a for a in attempt.answers.prefetch_related("selected_options")}
    submitted = attempt.status != ExamAttempt.STATUS_IN_PROGRESS
    visible = services.attempt_result_visible(attempt, now)
    show_key = visible and exam.show_correct_answers
    files = attachment_info([fid for a in answers.values() for fid in (a.attachment_ids or [])])
    section_ids = {questions[q].section_id for q in qids if q in questions}
    data = {
        "id": attempt.pk,
        "exam": {
            "id": exam.pk, "title": exam.title, "instructions": exam.instructions,
            "duration_minutes": exam.duration_minutes, "total_marks": exam.total_marks,
            "pass_marks": exam.pass_marks, "show_correct_answers": exam.show_correct_answers,
            "results_visibility": exam.results_visibility,
            "course_title": exam.course_offering.course.title,
        },
        "attempt_number": attempt.attempt_number,
        "status": attempt.status,
        "started_at": attempt.started_at,
        "deadline_at": attempt.deadline_at,
        "submitted_at": attempt.submitted_at,
        "auto_submitted": attempt.auto_submitted,
        "server_now": now,
        "result_visible": visible,
        "score": attempt.score if visible else None,
        "max_score": attempt.max_score,
        "passed": (
            attempt.score >= exam.pass_marks
            if visible and attempt.score is not None and exam.pass_marks is not None else None
        ),
        "feedback": attempt.feedback if visible else "",
        "sections": [
            {"id": s.pk, "title": s.title, "description": s.description}
            for s in exam.sections.filter(pk__in=section_ids)
        ],
        "questions": [
            public_question(questions[q], option_layout.get(str(q)), include_key=show_key)
            for q in qids if q in questions
        ],
        "answers": [],
    }
    for qid in qids:
        a = answers.get(qid)
        if a is None:
            continue
        row = answer_payload(a, include_marks=visible)
        if not visible and submitted:
            row.pop("flagged", None)
        row["attachments"] = [files[f] for f in (a.attachment_ids or []) if f in files]
        data["answers"].append(row)
    return data


class StudentAttemptViewSet(mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """
    /api/exams/my-attempts/{id}/          GET attempt (no keys)
    /api/exams/my-attempts/{id}/answers/  PATCH autosave {"answers": [...]}
    /api/exams/my-attempts/{id}/submit/   POST submit (optional final "answers")
    """
    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permissions = LEARNER_PERMISSIONS

    def get_queryset(self):
        return ExamAttempt.objects.filter(student=self.request.user).select_related(
            "exam__course_offering__course"
        )

    def _fresh(self):
        attempt = self.get_object()
        if services.expire_attempts([attempt]):
            attempt = self.get_queryset().get(pk=attempt.pk)
        return attempt

    def retrieve(self, request, *args, **kwargs):
        return Response(attempt_payload(self._fresh()))

    def _save_answers(self, attempt, rows):
        layout = attempt.layout or {}
        allowed = set(layout.get("questions") or [])
        questions = {
            q.pk: q for q in Question.objects.filter(pk__in=[r["question"] for r in rows])
            .prefetch_related("options")
        }
        for row in rows:
            q = questions.get(row["question"])
            if q is None or q.pk not in allowed:
                raise ValidationError({"answers": f"Question {row['question']} is not part of this attempt."})
            answer, _ = ExamAnswer.objects.get_or_create(attempt=attempt, question=q)
            if "selected_options" in row:
                ids = list(dict.fromkeys(row["selected_options"]))
                valid = set(o.pk for o in q.options.all())
                if any(i not in valid for i in ids):
                    raise ValidationError({"answers": "Invalid option."})
                if q.type in services.SINGLE_CHOICE_TYPES and len(ids) > 1:
                    raise ValidationError({"answers": "Choose only one option."})
                answer.selected_options.set(QuestionOption.objects.filter(pk__in=ids))
            if "text_answer" in row:
                answer.text_answer = row["text_answer"]
            if "scale_value" in row:
                value = row["scale_value"]
                cfg = q.config or {}
                if value is not None and not (int(cfg.get("min", 1)) <= value <= int(cfg.get("max", 5))):
                    raise ValidationError({"answers": "Scale value out of range."})
                answer.scale_value = value
            if "attachment_ids" in row:
                ids = list(dict.fromkeys(row["attachment_ids"]))
                owned = set(FileUpload.objects.filter(
                    pk__in=ids, owner=self.request.user, status=FileUpload.STATUS_UPLOADED
                ).values_list("pk", flat=True))
                if set(ids) - owned:
                    raise ValidationError({"answers": "Unknown file."})
                max_files = int((q.config or {}).get("max_files") or 1)
                if len(ids) > max_files:
                    raise ValidationError({"answers": f"At most {max_files} file(s)."})
                answer.attachment_ids = ids
            if "flagged" in row:
                answer.flagged = row["flagged"]
            answer.save()

    @action(detail=True, methods=["patch"])
    def answers(self, request, pk=None):
        attempt = self._fresh()
        if attempt.status != ExamAttempt.STATUS_IN_PROGRESS:
            return Response({"detail": "This attempt has been submitted.", "code": "submitted"},
                            status=status.HTTP_409_CONFLICT)
        ser = AnswersInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        with transaction.atomic():
            self._save_answers(attempt, ser.validated_data["answers"])
        now = timezone.now()
        return Response({"saved_at": now, "server_now": now, "deadline_at": attempt.deadline_at})

    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        attempt = self._fresh()
        if attempt.status == ExamAttempt.STATUS_IN_PROGRESS:
            rows = request.data.get("answers") if isinstance(request.data, dict) else None
            if rows:
                ser = AnswersInputSerializer(data={"answers": rows})
                ser.is_valid(raise_exception=True)
                with transaction.atomic():
                    self._save_answers(attempt, ser.validated_data["answers"])
            attempt = services.submit_attempt(attempt)
        attempt = self.get_queryset().get(pk=attempt.pk)
        return Response(attempt_payload(attempt))
