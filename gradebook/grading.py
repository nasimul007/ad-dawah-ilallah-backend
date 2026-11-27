"""Grading side effects shared by the gradebook and academics views."""
from decimal import Decimal, InvalidOperation

from django.utils import timezone

from academics.models import CourseEnrollment


def _final_str(sub):
    if sub.marks_obtained is None:
        return None
    a = sub.assignment
    penalty = a.late_penalty_percent or Decimal("0")
    late = bool(sub.submitted_at and a.due_at and sub.submitted_at > a.due_at)
    if late and penalty:
        return str((sub.marks_obtained * (Decimal("100") - penalty) / Decimal("100")).quantize(Decimal("0.01")))
    return str(sub.marks_obtained)


def after_submission_graded(sub, actor, request=None, previous_marks=None):
    """Notify the student and write an audit entry. Never raises."""
    from analytics.audit import log_action
    from engagement.services import notify

    a = sub.assignment
    if sub.marks_obtained is None:
        return
    try:
        notify(
            sub.student, "assignment_graded",
            title=f"“{a.title}” has been graded",
            body=f"{_final_str(sub)} / {a.max_marks}" + (f" — {sub.feedback[:200]}" if sub.feedback else ""),
            link=f"/assignments/{a.pk}",
            data={"assignment": a.pk, "submission": sub.pk},
        )
    except Exception:  # pragma: no cover - notify itself never raises
        pass
    log_action(
        actor, "assignment.grade", target=sub,
        summary=f"Graded {sub.student.full_name} on “{a.title}”: {sub.marks_obtained}/{a.max_marks}",
        changes={"marks_obtained": [str(previous_marks) if previous_marks is not None else None,
                                    str(sub.marks_obtained)]},
        request=request, institution=a.course_offering.institution,
    )


def after_assignment_published(assignment, actor=None, request=None):
    """Tell enrolled students about a new assignment."""
    from engagement.services import notify

    students = [
        e.student for e in CourseEnrollment.objects.filter(
            course_offering=assignment.course_offering, status__in=["active", "pending"]
        ).select_related("student")
    ]
    due = timezone.localtime(assignment.due_at).strftime("%d %b %Y, %H:%M")
    notify(
        students, "assignment_published",
        title=f"New assignment: {assignment.title}",
        body=f"{assignment.course_offering.course.title} · due {due}",
        link=f"/assignments/{assignment.pk}",
        data={"assignment": assignment.pk},
    )


def parse_marks(value, max_marks):
    """Decimal marks or raises ValueError with a user-facing message."""
    if value is None or value == "":
        return None
    try:
        d = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise ValueError("Marks must be a number.")
    if d < 0:
        raise ValueError("Marks cannot be negative.")
    if d > max_marks:
        raise ValueError(f"Marks cannot exceed the maximum of {max_marks}.")
    return d


def apply_grade(sub, marks, feedback, actor, request=None):
    """Grade one submission (marks already validated). Closes any open revision."""
    from .models import RevisionRequest

    previous = sub.marks_obtained
    sub.marks_obtained = marks
    if feedback is not None:
        sub.feedback = feedback
    sub.graded_by = actor
    sub.graded_at = timezone.now() if marks is not None else None
    sub.save(update_fields=["marks_obtained", "feedback", "graded_by", "graded_at"])
    if marks is not None:
        RevisionRequest.objects.filter(submission=sub).delete()
        if previous != marks:
            after_submission_graded(sub, actor, request, previous)
    return sub
