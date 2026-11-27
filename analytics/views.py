import csv
import datetime
import math

from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import generics
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from academics.models import Attendance, CourseEnrollment, CourseOffering
from accounts.permissions import HasPermissionCode
from accounts.scoping import is_platform_admin

from . import services as svc
from .models import AuditLog
from .serializers import AuditLogSerializer

TRUTHY = {"1", "true", "yes"}


def _int_param(request, name):
    raw = request.query_params.get(name)
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Instructor portal
# ─────────────────────────────────────────────────────────────────────────────

class TeachingOverviewView(APIView):
    """Offerings the caller teaches (or the institution's, with ?all=1 for course managers) + KPIs."""

    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permission = ["COURSES_VIEW", "COURSES_MANAGE"]

    def get(self, request):
        user = request.user
        include_all = request.query_params.get("all", "").lower() in TRUTHY
        qs = svc.offerings_for(user, include_all=include_all).exclude(status="cancelled")
        status_param = request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)
        offerings = list(
            qs.select_related("course", "academic_term").order_by("-status", "course__code")[:200]
        )
        ids = [o.id for o in offerings]
        metrics = svc.offering_metrics(ids)
        sessions = svc.next_sessions(ids)
        deadlines = svc.upcoming_deadlines(ids)

        # Running first, then draft, then completed.
        rank = {"running": 0, "draft": 1, "completed": 2}
        offerings.sort(key=lambda o: (rank.get(o.status, 3), o.course.code))
        results = [
            {
                **svc.offering_label(o),
                **metrics[o.id],
                "next_session": sessions.get(o.id),
                "upcoming_deadlines": deadlines.get(o.id, []),
            }
            for o in offerings
        ]
        totals = {
            "offerings": len(results),
            "students": sum(r["student_count"] for r in results),
            "pending_grading": sum(r["pending_grading"] for r in results),
            "sessions_today": sum(
                1 for r in results
                if r["next_session"] and r["next_session"]["session_date"] == timezone.localdate()
            ),
        }
        return Response({
            "scope": "institution" if include_all and svc.can_manage_courses(user) else "mine",
            "can_view_all": svc.can_manage_courses(user),
            "totals": totals,
            "results": results,
        })


class TeachingRosterView(APIView):
    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permission = ["COURSES_VIEW", "COURSES_MANAGE"]

    def get(self, request, offering_id):
        offering = get_object_or_404(
            CourseOffering.objects.select_related("course", "academic_term"), pk=offering_id
        )
        if not svc.can_view_offering(request.user, offering):
            raise PermissionDenied("You do not teach this course offering.")

        rows = svc.student_metrics([offering.id])
        from accounts.models import User

        students = {
            u.id: u for u in User.objects.filter(id__in=[sid for (_, sid) in rows]).only(
                "id", "full_name", "username", "email"
            )
        }
        results = []
        for (_, sid), m in rows.items():
            u = students.get(sid)
            results.append({
                "student": {
                    "id": sid,
                    "name": (u.full_name or u.username) if u else str(sid),
                    "username": u.username if u else "",
                    "email": getattr(u, "email", "") if u else "",
                },
                **m,
            })
        results.sort(key=lambda r: (not r["at_risk"], r["student"]["name"].lower()))
        metrics = svc.offering_metrics([offering.id])[offering.id]
        return Response({
            "offering": svc.offering_label(offering),
            "summary": {
                **metrics,
                "at_risk_count": sum(1 for r in results if r["at_risk"]),
                "roster_size": len(results),
            },
            "thresholds": {
                "attendance": svc.AT_RISK_ATTENDANCE,
                "missing": svc.AT_RISK_MISSING,
                "avg_score": svc.AT_RISK_AVG,
            },
            "results": results,
        })


class GradingQueueView(APIView):
    """Unified queue of ungraded assignment submissions + exam attempts needing review."""

    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permission = ["ASSIGNMENTS_GRADE", "EXAMS_GRADE", "COURSES_MANAGE"]

    def get(self, request):
        user = request.user
        # Default: what I teach. Course managers can widen to the institution
        # with ?all=1, and do so automatically when they teach nothing.
        offerings = svc.taught_offerings(user)
        scope = "mine"
        if svc.can_manage_courses(user) and (
            request.query_params.get("all", "").lower() in TRUTHY or not offerings.exists()
        ):
            offerings = svc.institution_offerings(user)
            scope = "institution"

        offering_id = _int_param(request, "offering")
        if offering_id:
            offerings = offerings.filter(id=offering_id)

        items = svc.grading_queue_items(user, offerings)
        counts = {
            "total": len(items),
            "assignment": sum(1 for i in items if i["type"] == "assignment"),
            "exam": sum(1 for i in items if i["type"] == "exam"),
            "overdue": sum(1 for i in items if i["overdue"]),
        }
        # Offerings that currently have work waiting, for the filter dropdown.
        offering_options = {}
        for i in items:
            offering_options.setdefault(i["offering"]["id"], {**i["offering"], "count": 0})
            offering_options[i["offering"]["id"]]["count"] += 1

        kind = request.query_params.get("type")
        if kind in ("assignment", "exam"):
            items = [i for i in items if i["type"] == kind]
        if request.query_params.get("overdue", "").lower() in TRUTHY:
            items = [i for i in items if i["overdue"]]
        if request.query_params.get("order") == "newest":
            items.reverse()

        page_size = min(max(_int_param(request, "page_size") or 25, 1), 200)
        page = max(_int_param(request, "page") or 1, 1)
        total = len(items)
        start = (page - 1) * page_size
        return Response({
            "scope": scope,
            "can_view_all": svc.can_manage_courses(user),
            "counts": counts,
            "offerings": sorted(offering_options.values(), key=lambda o: o["label"]),
            "sla_days": svc.GRADING_SLA_DAYS,
            "count": total,
            "page": page,
            "page_size": page_size,
            "total_pages": math.ceil(total / page_size) if total else 0,
            "results": items[start:start + page_size],
        })


# ─────────────────────────────────────────────────────────────────────────────
# Institution dashboard
# ─────────────────────────────────────────────────────────────────────────────

class OverviewView(APIView):
    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permission = "ANALYTICS_VIEW"

    def _range(self, request, now):
        today = timezone.localdate(now)
        date_from = parse_date(request.query_params.get("from") or "")
        date_to = parse_date(request.query_params.get("to") or "")
        if date_from and date_to and date_from <= date_to:
            days = (date_to - date_from).days + 1
            end_date = date_to
        else:
            days = _int_param(request, "days") or 30
            days = min(max(days, 7), 366)
            end_date = today
        start_date = end_date - datetime.timedelta(days=days - 1)
        tz = timezone.get_current_timezone()
        start = datetime.datetime.combine(start_date, datetime.time.min, tzinfo=tz)
        end = datetime.datetime.combine(end_date + datetime.timedelta(days=1), datetime.time.min, tzinfo=tz)
        return start_date, end_date, start, end, days

    def get(self, request):
        user = request.user
        institution_id = None
        if is_platform_admin(user):
            institution_id = _int_param(request, "institution")
        elif user.institution_id is None:
            raise PermissionDenied("Your account is not assigned to an institution.")
        else:
            institution_id = user.institution_id

        now = timezone.now()
        start_date, end_date, start, end, days = self._range(request, now)
        prev_start = start - datetime.timedelta(days=days)
        prev_start_date = start_date - datetime.timedelta(days=days)

        offerings = svc.institution_offerings(user, institution_id)
        enrollments = CourseEnrollment.objects.filter(course_offering__in=offerings)
        attendance = Attendance.objects.filter(class_session__course_offering__in=offerings)

        # KPIs ─────────────────────────────────────────────
        enr = enrollments.aggregate(
            active=Count("id", filter=Q(status="active")),
            completed=Count("id", filter=Q(status="completed")),
            finished=Count("id", filter=Q(status__in=("completed", "dropped", "failed"))),
            new=Count("id", filter=Q(created_at__gte=start, created_at__lt=end)),
            new_prev=Count("id", filter=Q(created_at__gte=prev_start, created_at__lt=start)),
            pending=Count("id", filter=Q(status="pending")),
        )
        students = enrollments.filter(status="active").values("student_id").distinct().count()

        def att_rate(d_from, d_to):
            a = attendance.filter(
                class_session__session_date__gte=d_from, class_session__session_date__lte=d_to
            ).exclude(status="excused").aggregate(
                total=Count("id"), ok=Count("id", filter=Q(status__in=svc.ATTENDED))
            )
            return svc._pct(a["ok"], a["total"])

        attendance_now = att_rate(start_date, end_date)
        attendance_prev = att_rate(prev_start_date, start_date - datetime.timedelta(days=1))

        EnrollmentRequest = svc.get_model("catalog.EnrollmentRequest")
        pending_requests = enr["pending"]
        pending_source = "enrollments"
        if EnrollmentRequest is not None:
            try:
                pending_requests = EnrollmentRequest.objects.filter(
                    course_offering__in=offerings, status="pending"
                ).count()
                pending_source = "requests"
            except Exception:  # pragma: no cover - contract drift
                pass

        ManualPayment = svc.get_model("catalog.ManualPayment")
        revenue = None
        revenue_series = []
        if ManualPayment is not None:
            try:
                payments = ManualPayment.objects.all()
                if institution_id:
                    payments = payments.filter(institution_id=institution_id)
                this_month = end_date.replace(day=1)
                last_month = (this_month - datetime.timedelta(days=1)).replace(day=1)
                agg = payments.filter(status="verified").aggregate(
                    current=Sum("amount", filter=Q(verified_at__date__gte=this_month, verified_at__date__lte=end_date)),
                    previous=Sum("amount", filter=Q(verified_at__date__gte=last_month, verified_at__date__lt=this_month)),
                )
                pending_payments = payments.filter(status="pending").count()
                revenue = {
                    "current": float(agg["current"] or 0),
                    "previous": float(agg["previous"] or 0),
                    "pending_payments": pending_payments,
                }
                revenue_series = svc.revenue_per_month(payments, end_date, months=6)
            except Exception:  # pragma: no cover - contract drift
                revenue = None
                revenue_series = []

        kpis = {
            "students": students,
            "active_enrollments": enr["active"],
            "new_enrollments": {"current": enr["new"], "previous": enr["new_prev"]},
            "pending_requests": pending_requests,
            "pending_source": pending_source,
            "revenue": revenue,
            "completion_rate": svc._pct(enr["completed"], enr["finished"]),
            "attendance_rate": {"current": attendance_now, "previous": attendance_prev},
        }

        # Time series ──────────────────────────────────────
        series = {
            "enrollments_per_week": svc.enrollments_per_week(enrollments, start, end),
            "attendance_per_week": svc.attendance_per_week(attendance, start_date, end_date),
            "revenue_per_month": revenue_series,
        }

        # Top courses ──────────────────────────────────────
        top = list(
            enrollments.values("course_offering__course_id", "course_offering__course__code",
                               "course_offering__course__title")
            .annotate(
                enrollments=Count("id", filter=Q(status__in=("active", "completed"))),
                new=Count("id", filter=Q(created_at__gte=start, created_at__lt=end)),
                completed=Count("id", filter=Q(status="completed")),
                finished=Count("id", filter=Q(status__in=("completed", "dropped", "failed"))),
            )
            .order_by("-enrollments", "-new")[:5]
        )
        top_courses = [
            {
                "course_id": r["course_offering__course_id"],
                "code": r["course_offering__course__code"],
                "title": r["course_offering__course__title"],
                "enrollments": r["enrollments"],
                "new": r["new"],
                "completion_rate": svc._pct(r["completed"], r["finished"]),
            }
            for r in top if r["enrollments"] or r["new"]
        ]

        # Offering health + at-risk ────────────────────────
        running = list(
            offerings.filter(status="running").select_related("course", "academic_term")[:100]
        )
        running_ids = [o.id for o in running]
        om = svc.offering_metrics(running_ids, now=now)
        order = {"critical": 0, "watch": 1, "good": 2}
        health = sorted(
            (
                {**svc.offering_label(o), **om[o.id], "health": svc.health_status(om[o.id])}
                for o in running
            ),
            key=lambda r: (order[r["health"]], r["course_code"]),
        )

        sm = svc.student_metrics(running_ids, now=now)
        risky = [(k, m) for k, m in sm.items() if m["at_risk"]]
        risky.sort(key=lambda km: (-len(km[1]["risk_reasons"]), km[1]["attendance_rate"] or 0))
        from accounts.models import User

        names = dict(
            (u["id"], u["full_name"] or u["username"])
            for u in User.objects.filter(id__in={k[1] for k, _ in risky[:50]}).values("id", "full_name", "username")
        )
        labels = {o.id: svc.offering_label(o) for o in running}
        at_risk = [
            {
                "student": {"id": sid, "name": names.get(sid, str(sid))},
                "offering": {"id": oid, "label": labels[oid]["label"]},
                "attendance_rate": m["attendance_rate"],
                "assignments_missing": m["assignments_missing"],
                "avg_score": m["avg_score"],
                "risk_reasons": m["risk_reasons"],
                "last_activity": m["last_activity"],
            }
            for (oid, sid), m in risky[:50]
        ]

        return Response({
            "institution": institution_id,
            "range": {
                "from": start_date, "to": end_date, "days": days,
                "previous_from": prev_start_date, "previous_to": start_date - datetime.timedelta(days=1),
            },
            "kpis": kpis,
            "series": series,
            "top_courses": top_courses,
            "offering_health": health,
            "at_risk": at_risk,
            "at_risk_total": len(risky),
            "thresholds": {
                "attendance": svc.AT_RISK_ATTENDANCE,
                "missing": svc.AT_RISK_MISSING,
                "avg_score": svc.AT_RISK_AVG,
            },
        })


# ─────────────────────────────────────────────────────────────────────────────
# Audit log
# ─────────────────────────────────────────────────────────────────────────────

class AuditLogQuerysetMixin:
    permission_classes = [IsAuthenticated, HasPermissionCode]
    required_permission = "SYSTEM_VIEW_AUDIT_LOGS"

    def base_queryset(self):
        user = self.request.user
        qs = AuditLog.objects.select_related("actor", "institution")
        if is_platform_admin(user):
            inst = _int_param(self.request, "institution")
            return qs.filter(institution_id=inst) if inst else qs
        if user.institution_id is None:
            return qs.none()
        return qs.filter(institution_id=user.institution_id)

    def get_queryset(self):
        qs = self.base_queryset()
        p = self.request.query_params
        actor = _int_param(self.request, "actor")
        if actor:
            qs = qs.filter(actor_id=actor)
        if p.get("action"):
            qs = qs.filter(action__startswith=p["action"].strip())
        if p.get("target_type"):
            qs = qs.filter(target_type=p["target_type"].strip())
        if p.get("target_id"):
            qs = qs.filter(target_id=p["target_id"].strip())
        date_from = parse_date(p.get("date_from") or "")
        date_to = parse_date(p.get("date_to") or "")
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        if p.get("search"):
            term = p["search"].strip()
            qs = qs.filter(
                Q(summary__icontains=term) | Q(actor__full_name__icontains=term)
                | Q(actor__username__icontains=term) | Q(action__icontains=term)
            )
        return qs.order_by("-created_at", "-id")


class AuditLogListView(AuditLogQuerysetMixin, generics.ListAPIView):
    serializer_class = AuditLogSerializer


class AuditLogFacetsView(AuditLogQuerysetMixin, APIView):
    """Distinct actions / target types / actors to populate the filter controls."""

    def get(self, request):
        qs = self.base_queryset()
        actions = sorted(set(qs.values_list("action", flat=True).distinct()[:500]))
        prefixes = sorted({a.split(".")[0] for a in actions if a})
        target_types = sorted(t for t in set(qs.values_list("target_type", flat=True).distinct()[:200]) if t)
        actors = list(
            qs.exclude(actor__isnull=True)
            .values("actor_id", "actor__full_name", "actor__username")
            .annotate(n=Count("id")).order_by("-n")[:100]
        )
        return Response({
            "actions": actions,
            "action_prefixes": prefixes,
            "target_types": target_types,
            "actors": [
                {"id": a["actor_id"], "name": a["actor__full_name"] or a["actor__username"], "count": a["n"]}
                for a in actors
            ],
        })


class AuditLogExportView(AuditLogQuerysetMixin, APIView):
    MAX_ROWS = 10000

    def get(self, request):
        qs = self.get_queryset()[: self.MAX_ROWS]
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
        response["Content-Disposition"] = f'attachment; filename="audit-log-{stamp}.csv"'
        response.write("﻿")  # BOM so Excel opens UTF-8 (Bengali names) correctly
        writer = csv.writer(response)
        writer.writerow([
            "created_at", "actor_id", "actor", "institution", "action",
            "target_type", "target_id", "summary", "changes", "ip_address",
        ])
        import json

        for log in qs:
            writer.writerow([
                timezone.localtime(log.created_at).isoformat(),
                log.actor_id or "",
                _csv_safe((log.actor.full_name or log.actor.username) if log.actor else ""),
                log.institution.name if log.institution else "",
                log.action,
                log.target_type,
                log.target_id,
                _csv_safe(log.summary),
                _csv_safe(json.dumps(log.changes, ensure_ascii=False, default=str)),
                log.ip_address or "",
            ])
        return response


def _csv_safe(value):
    """Neutralise spreadsheet formula injection."""
    value = value or ""
    if value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value
