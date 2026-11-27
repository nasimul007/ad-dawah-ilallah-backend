import csv

from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from academics.models import (
    AssignmentSubmission, Assignment, Course, CourseEnrollment, CourseOffering, CourseResult,
)
from accounts.scoping import SCOPE_ALL, SCOPE_LEARNER, user_scope
from analytics.audit import log_action
from engagement.services import notify
from files.models import FileUpload
from files.urls_helpers import file_download_url

from . import services as S
from .grading import apply_grade, parse_marks
from .models import LeaderboardPreference, RevisionRequest


def _offering_or_404(pk):
    return get_object_or_404(
        CourseOffering.objects.select_related("course", "academic_term", "institution"), pk=pk
    )


def _require_view(user, offering):
    if not S.can_view_offering_gradebook(user, offering):
        raise PermissionDenied("You can't view the gradebook for this offering.")


def _require_grade(user, offering):
    if not S.can_grade_offering(user, offering):
        raise PermissionDenied("Only instructors of this offering can grade it.")


# ─── student ───────────────────────────────────────────────────────────────

class MyResultsView(APIView):
    """GET /api/gradebook/me/ — the caller's own result board."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(S.student_board(request.user))


# ─── staff gradebook ───────────────────────────────────────────────────────

class GradebookOfferingsView(APIView):
    """GET /api/gradebook/offerings/ — offerings whose gradebook the caller may open."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        scope = user_scope(user)
        if scope == SCOPE_LEARNER:
            return Response([])
        qs = CourseOffering.objects.select_related("course", "academic_term").exclude(status="cancelled")
        if scope != SCOPE_ALL:
            qs = qs.filter(institution_id=user.institution_id)
            if not user.has_permission_code("ANALYTICS_VIEW"):
                from django.db.models import Q
                qs = qs.filter(
                    Q(instructors__user=user) | Q(primary_educator=user) | Q(coordinator=user)
                ).distinct()
        qs = qs.order_by("-academic_term__start_date", "course__code")[:300]
        data = []
        for o in qs:
            row = S.offering_summary(o)
            row["can_grade"] = S.can_grade_offering(user, o)
            data.append(row)
        return Response(data)


class OfferingGradebookView(APIView):
    """GET /api/gradebook/offerings/<id>/ — students x items matrix."""
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        offering = _offering_or_404(pk)
        _require_view(request.user, offering)
        data = S.offering_matrix(offering, staff_view=True)
        data["can_grade"] = S.can_grade_offering(request.user, offering)
        return Response(data)


class OfferingGradebookCSVView(APIView):
    """GET /api/gradebook/offerings/<id>/export.csv"""
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        offering = _offering_or_404(pk)
        _require_view(request.user, offering)
        data = S.offering_matrix(offering, staff_view=True)
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        name = f"gradebook-{offering.course.code}-{offering.section_code or offering.pk}.csv"
        resp["Content-Disposition"] = f'attachment; filename="{name}"'
        resp.write("﻿")  # Excel-friendly UTF-8 (Bengali names)
        w = csv.writer(resp)
        cols = data["columns"]
        w.writerow(
            ["Student", "Username"]
            + [f"{c['title']} ({c['kind']}, /{c['max_marks']})" for c in cols]
            + ["Total %", "Letter", "Rank", "Missing"]
        )
        for r in data["rows"]:
            line = [r["student"]["full_name"], r["student"]["username"]]
            for c in cols:
                cell = r["cells"][c["key"]]
                line.append(cell["score"] if cell["status"] == "graded" else cell["status"])
            t = r["total"]
            line += [t["percent"] if t["percent"] is not None else "", t["letter"] or "", r["rank"] or "", r["missing"]]
            w.writerow(line)
        log_action(request.user, "gradebook.export", target=offering,
                   summary=f"Exported gradebook CSV for {offering}", request=request,
                   institution=offering.institution)
        return resp


class CalculateCourseResultsView(APIView):
    """POST /api/gradebook/offerings/<id>/calculate-results/ — upsert CourseResult from totals."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        offering = _offering_or_404(pk)
        _require_grade(request.user, offering)
        data = S.offering_matrix(offering, staff_view=True)
        enrollments = {
            e.student_id: e for e in CourseEnrollment.objects.filter(
                course_offering=offering, status__in=S.COUNTED_ENROLLMENT_STATUSES
            )
        }
        n = 0
        with transaction.atomic():
            for r in data["rows"]:
                e = enrollments.get(r["student"]["id"])
                if e is None:
                    continue
                t = r["total"]
                pct = t["percent"]
                defaults = {
                    "total_marks": round(pct or 0, 2),
                    "grade": t["letter"] or "I",
                    "grade_point": t["grade_point"],
                    "result_status": "incomplete" if pct is None else ("pass" if pct >= S.PASS_PERCENT else "fail"),
                }
                CourseResult.objects.update_or_create(enrollment=e, defaults=defaults)
                n += 1
        log_action(request.user, "gradebook.calculate_results", target=offering,
                   summary=f"Calculated {n} course results for {offering}", request=request,
                   institution=offering.institution)
        return Response({"message": f"Calculated {n} results.", "count": n})


class PublishCourseResultsView(APIView):
    """POST /api/gradebook/offerings/<id>/publish-results/"""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        offering = _offering_or_404(pk)
        _require_grade(request.user, offering)
        qs = CourseResult.objects.filter(
            enrollment__course_offering=offering, published_at__isnull=True
        ).select_related("enrollment__student")
        rows = list(qs)
        if not rows:
            return Response({"message": "Nothing to publish.", "count": 0})
        now = timezone.now()
        CourseResult.objects.filter(pk__in=[r.pk for r in rows]).update(published_at=now)
        notify(
            [r.enrollment.student for r in rows], "result_published",
            title=f"Final result published: {offering.course.title}",
            body="Your final grade for this course is now available.",
            link="/results", data={"offering": offering.pk},
        )
        log_action(request.user, "gradebook.publish_results", target=offering,
                   summary=f"Published {len(rows)} course results for {offering}", request=request,
                   institution=offering.institution)
        return Response({"message": f"Published {len(rows)} results.", "count": len(rows)})


# ─── assignment grading (SpeedGrader) ──────────────────────────────────────

def _submission_payload(request, sub):
    rev = getattr(sub, "revision_request", None)
    att = sub.attachment
    return {
        "id": sub.pk,
        "submitted_at": sub.submitted_at.isoformat(),
        "text_answer": sub.text_answer or "",
        "attachment": {
            "id": att.pk, "original_filename": att.original_filename, "mime_type": att.mime_type,
            "size": att.size_bytes,
            "url": file_download_url(request, att.pk),
        } if att else None,
        "marks_obtained": str(sub.marks_obtained) if sub.marks_obtained is not None else None,
        "feedback": sub.feedback or "",
        "graded_at": sub.graded_at.isoformat() if sub.graded_at else None,
        "graded_by": sub.graded_by.full_name if sub.graded_by_id else None,
        "revision": {
            "note": rev.note, "requested_at": rev.requested_at.isoformat(),
            "resubmitted_at": rev.resubmitted_at.isoformat() if rev.resubmitted_at else None,
            "open": rev.is_open,
        } if rev else None,
    }


class AssignmentGradingView(APIView):
    """GET /api/gradebook/assignments/<id>/grading/ — roster + submissions for grading."""
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        a = get_object_or_404(
            Assignment.objects.select_related("course_offering__course", "course_offering__academic_term"), pk=pk
        )
        offering = a.course_offering
        _require_view(request.user, offering)
        now = timezone.now()
        items = S.load_items([offering.pk], now)[offering.pk]
        item = next(i for i in items if i.key == f"assignment:{a.pk}")
        students = S.offering_students([offering.pk])[offering.pk]
        subs = {
            s.student_id: s for s in AssignmentSubmission.objects.filter(assignment=a)
            .select_related("attachment", "graded_by", "revision_request")
        }
        roster = []
        for st in students:
            sub = subs.get(st.pk)
            cell = S._assignment_cell(item, sub, now)
            roster.append({
                "student": {"id": st.pk, "full_name": st.full_name, "username": st.username,
                            "profile_photo": st.profile_photo},
                "status": cell.status, "is_late": cell.is_late,
                "final_marks": S._r(cell.score) if cell.status == "graded" else None,
                "percent": S._r(cell.percent, 1) if cell.status == "graded" else None,
                "submission": _submission_payload(request, sub) if sub else None,
            })
        return Response({
            "assignment": {
                "id": a.pk, "title": a.title, "description": a.description or "", "type": a.type,
                "max_marks": str(a.max_marks), "due_at": a.due_at.isoformat(),
                "allow_late_submission": a.allow_late_submission,
                "late_penalty_percent": str(a.late_penalty_percent) if a.late_penalty_percent is not None else None,
                "instruction_file_url": file_download_url(request, a.instruction_file_id) if a.instruction_file_id else None,
            },
            "offering": S.offering_summary(offering),
            "can_grade": S.can_grade_offering(request.user, offering),
            "roster": roster,
        })


class BulkGradeView(APIView):
    """
    POST /api/gradebook/submissions/grade/
    {"grades": [{"submission": id, "marks_obtained": "8.5" | null, "feedback": "..."}]}
    All-or-nothing; every submission must belong to an offering the caller grades.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        grades = request.data.get("grades")
        if not isinstance(grades, list) or not grades:
            raise ValidationError({"grades": "Provide a non-empty list."})
        if len(grades) > 500:
            raise ValidationError({"grades": "At most 500 grades at once."})
        ids = []
        for g in grades:
            try:
                ids.append(int(g.get("submission")))
            except (TypeError, ValueError, AttributeError):
                raise ValidationError({"grades": "Each entry needs a numeric `submission`."})
        subs = {
            s.pk: s for s in AssignmentSubmission.objects.filter(pk__in=ids)
            .select_related("assignment__course_offering__institution", "student")
        }
        checked = set()
        errors = {}
        parsed = []
        for g, sid in zip(grades, ids):
            sub = subs.get(sid)
            if sub is None:
                errors[str(sid)] = "Submission not found."
                continue
            off = sub.assignment.course_offering
            if off.pk not in checked:
                _require_grade(request.user, off)
                checked.add(off.pk)
            try:
                marks = parse_marks(g.get("marks_obtained"), sub.assignment.max_marks)
            except ValueError as exc:
                errors[str(sid)] = str(exc)
                continue
            fb = g.get("feedback")
            parsed.append((sub, marks, fb if fb is None else str(fb)[:5000]))
        if errors:
            raise ValidationError({"errors": errors})
        with transaction.atomic():
            for sub, marks, fb in parsed:
                apply_grade(sub, marks, fb, request.user, request)
        return Response({"updated": len(parsed), "submissions": [
            {"id": s.pk, "marks_obtained": str(s.marks_obtained) if s.marks_obtained is not None else None,
             "feedback": s.feedback or "", "graded_at": s.graded_at.isoformat() if s.graded_at else None}
            for s, _, _ in parsed
        ]})


class ReturnForRevisionView(APIView):
    """POST /api/gradebook/submissions/<id>/return/ {"note": "..."}"""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        sub = get_object_or_404(
            AssignmentSubmission.objects.select_related("assignment__course_offering", "student"), pk=pk
        )
        _require_grade(request.user, sub.assignment.course_offering)
        note = str(request.data.get("note") or "")[:5000]
        with transaction.atomic():
            sub.marks_obtained = None
            sub.graded_at = None
            sub.graded_by = request.user
            if note:
                sub.feedback = note
            sub.save(update_fields=["marks_obtained", "graded_at", "graded_by", "feedback"])
            RevisionRequest.objects.update_or_create(
                submission=sub,
                defaults={"note": note, "requested_by": request.user,
                          "requested_at": timezone.now(), "resubmitted_at": None},
            )
        a = sub.assignment
        notify(sub.student, "assignment_graded", title=f"“{a.title}” was returned for revision",
               body=note[:300], link=f"/assignments/{a.pk}", data={"assignment": a.pk, "submission": sub.pk})
        log_action(request.user, "assignment.return_for_revision", target=sub,
                   summary=f"Returned {sub.student.full_name}'s “{a.title}” for revision", request=request,
                   institution=a.course_offering.institution)
        return Response({"status": "returned"})


class ResubmitView(APIView):
    """POST /api/gradebook/submissions/<id>/resubmit/ — student replaces a returned submission."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        sub = get_object_or_404(AssignmentSubmission.objects.select_related("assignment"), pk=pk)
        if sub.student_id != request.user.pk:
            raise PermissionDenied("This is not your submission.")
        rev = RevisionRequest.objects.filter(submission=sub, resubmitted_at__isnull=True).first()
        if rev is None:
            raise ValidationError({"detail": "This submission was not returned for revision."})
        text = request.data.get("text_answer")
        file_id = request.data.get("attachment_file_id")
        fields = []
        if text is not None:
            sub.text_answer = str(text)[:50000]
            fields.append("text_answer")
        if file_id:
            f = FileUpload.objects.filter(pk=file_id).first()
            if (
                f is None or f.used_for != "assignment_submission" or f.entity_id != sub.assignment_id
                or f.status != FileUpload.STATUS_UPLOADED or f.owner_id != request.user.pk
            ):
                raise ValidationError({"attachment_file_id": "This file was not uploaded for this assignment."})
            sub.attachment = f
            fields.append("attachment")
        if not fields:
            raise ValidationError({"detail": "Provide a new answer or file."})
        sub.save(update_fields=fields)
        rev.resubmitted_at = timezone.now()
        rev.save(update_fields=["resubmitted_at"])
        return Response({"status": "resubmitted"})


# ─── leaderboard ───────────────────────────────────────────────────────────

ANON = "Anonymous learner"


class LeaderboardView(APIView):
    """
    GET /api/gradebook/leaderboard/?scope=offering&offering=<id>
                                   |scope=course&course=<id>
                                   |scope=institution[&institution=<id> platform admins]
        &period=all|term|month &limit=10
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        scope_kind = user_scope(user)
        is_staff = scope_kind != SCOPE_LEARNER
        scope = request.query_params.get("scope", "institution")
        period = request.query_params.get("period", "all")
        if scope not in ("offering", "course", "institution"):
            raise ValidationError({"scope": "Use offering, course or institution."})
        if period not in ("all", "term", "month"):
            raise ValidationError({"period": "Use all, term or month."})
        try:
            limit = max(1, min(100, int(request.query_params.get("limit", 10))))
        except ValueError:
            limit = 10

        mine = S.student_offering_ids(user) if not is_staff else set()
        label = ""
        offering = course = None
        institution_id = user.institution_id
        if scope == "offering":
            offering = get_object_or_404(CourseOffering.objects.select_related("course"), pk=_int_param(request, "offering"))
            if is_staff:
                if scope_kind != SCOPE_ALL and offering.institution_id != user.institution_id:
                    raise PermissionDenied()
            elif offering.pk not in mine:
                raise PermissionDenied("You can only see leaderboards of your own courses.")
            institution_id = offering.institution_id
            label = f"{offering.course.title}" + (f" · {offering.section_code}" if offering.section_code else "")
        elif scope == "course":
            course = get_object_or_404(Course, pk=_int_param(request, "course"))
            if is_staff:
                if scope_kind != SCOPE_ALL and course.institution_id != user.institution_id:
                    raise PermissionDenied()
            elif not CourseOffering.objects.filter(course=course, pk__in=mine).exists():
                raise PermissionDenied("You can only see leaderboards of your own courses.")
            institution_id = course.institution_id
            label = course.title
        else:
            if scope_kind == SCOPE_ALL and request.query_params.get("institution"):
                institution_id = _int_param(request, "institution")
            if institution_id is None:
                return Response({"scope": scope, "period": period, "label": "", "participants": 0,
                                 "entries": [], "me": None, "scoring": _scoring()})
            from institutions.models import Institution
            inst = Institution.objects.filter(pk=institution_id).first()
            label = inst.name if inst else ""

        offering_ids = S.scoped_offerings(scope, offering=offering, course=course, institution_id=institution_id)
        since = S.period_start(period, institution_id)
        rows = S.leaderboard_scores(offering_ids, since)
        ranks = S.competition_rank([(r["user"].pk, r["score"]) for r in rows])
        rows.sort(key=lambda r: (-r["score"], r["user"].full_name.lower()))
        hidden = set(
            LeaderboardPreference.objects.filter(
                user_id__in=[r["user"].pk for r in rows], show_name=False
            ).values_list("user_id", flat=True)
        )

        def present(r):
            u = r["user"]
            me = u.pk == user.pk
            anonymous = u.pk in hidden and not is_staff and not me
            return {
                "rank": ranks.get(u.pk),
                "user_id": None if anonymous else u.pk,
                "name": ANON if anonymous else u.full_name,
                "avatar": None if anonymous else u.profile_photo,
                "anonymous": anonymous,
                "hidden_by_choice": u.pk in hidden,
                "is_me": me,
                "score": r["score"],
                "breakdown": r["breakdown"],
            }

        me_row = next((present(r) for r in rows if r["user"].pk == user.pk), None)
        return Response({
            "scope": scope, "period": period, "label": label,
            "since": since.isoformat() if since else None,
            "participants": len(rows),
            "entries": [present(r) for r in rows[:limit]],
            "me": me_row,
            "scoring": _scoring(),
        })


def _scoring():
    return {
        "points_per_percent": S.POINTS_PER_PERCENT,
        "on_time_bonus": S.ON_TIME_BONUS,
        "attendance_bonus_max": S.ATTENDANCE_BONUS_MAX,
    }


class LeaderboardPreferenceView(APIView):
    """GET/PUT /api/gradebook/leaderboard/preference/ {"show_name": bool}"""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        pref = LeaderboardPreference.objects.filter(user=request.user).first()
        return Response({"show_name": pref.show_name if pref else True})

    def put(self, request):
        value = request.data.get("show_name")
        if not isinstance(value, bool):
            raise ValidationError({"show_name": "Must be true or false."})
        pref, _ = LeaderboardPreference.objects.update_or_create(
            user=request.user, defaults={"show_name": value}
        )
        return Response({"show_name": pref.show_name}, status=status.HTTP_200_OK)

    patch = put


def _int_param(request, name):
    try:
        return int(request.query_params.get(name) or 0)
    except (TypeError, ValueError):
        raise ValidationError({name: "Must be a number."})
