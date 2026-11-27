"""Background jobs: announcement publishing and due-date reminders."""
import datetime
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from .services import notify

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- announcements

def announcement_recipients(ann):
    from academics.models import CourseEnrollment, CourseInstructor
    from accounts.models import User

    from .access import ENROLLED_STATUSES

    if ann.course_offering_id is None:
        qs = User.objects.filter(institution_id=ann.institution_id, is_active=True)
    else:
        student_ids = CourseEnrollment.objects.filter(
            course_offering_id=ann.course_offering_id, status__in=ENROLLED_STATUSES
        ).values_list("student_id", flat=True)
        teacher_ids = CourseInstructor.objects.filter(
            course_offering_id=ann.course_offering_id
        ).values_list("user_id", flat=True)
        qs = User.objects.filter(is_active=True).filter(
            pk__in=list(student_ids) + list(teacher_ids)
        )
    if ann.author_id:
        qs = qs.exclude(pk=ann.author_id)
    return list(qs)


def publish_announcement(ann):
    """Notify recipients once, when the announcement is live. Idempotent."""
    from .models import Announcement

    now = timezone.now()
    if ann.notified_at is not None or ann.publish_at > now:
        return False
    # Claim it atomically so concurrent workers don't double-notify.
    claimed = Announcement.objects.filter(pk=ann.pk, notified_at__isnull=True).update(notified_at=now)
    if not claimed:
        return False
    ann.notified_at = now
    notify(
        announcement_recipients(ann),
        kind="announcement",
        title=ann.title,
        body=(ann.body or "")[:300],
        link="/announcements",
        data={"announcement_id": ann.pk, "course_offering_id": ann.course_offering_id},
        email=ann.send_email,
    )
    return True


def publish_scheduled_announcements():
    from .models import Announcement

    count = 0
    for ann in Announcement.objects.filter(notified_at__isnull=True, publish_at__lte=timezone.now()):
        count += int(publish_announcement(ann))
    return count


# ---------------------------------------------------------------- reminders

def _remind(user, kind, object_id, title, body, link, data):
    """Send a reminder unless one was already sent for (user, kind, object)."""
    from .models import DueReminder

    try:
        with transaction.atomic():
            _, created = DueReminder.objects.get_or_create(user=user, kind=kind, object_id=object_id)
    except IntegrityError:
        created = False
    if not created:
        return False
    notify([user], kind=kind, title=title, body=body, link=link, data=data, email=True)
    return True


def send_due_reminders(now=None, window_hours=24):
    """Remind students of assignments/exams closing within the window. Returns count sent."""
    from academics.models import Assignment, CourseEnrollment

    now = now or timezone.now()
    until = now + datetime.timedelta(hours=window_hours)
    sent = 0

    for a in Assignment.objects.filter(due_at__gt=now, due_at__lte=until).select_related("course_offering"):
        submitted = set(a.submissions.values_list("student_id", flat=True))
        enrollments = CourseEnrollment.objects.filter(
            course_offering_id=a.course_offering_id, status="active"
        ).select_related("student")
        for e in enrollments:
            if e.student_id in submitted or not e.student.is_active:
                continue
            sent += int(_remind(
                e.student, "assignment_due", a.pk,
                title=f"Due soon: {a.title}",
                body=f"Due {timezone.localtime(a.due_at):%d %b %Y, %H:%M}",
                link="/assignments",
                data={"assignment_id": a.pk, "due_at": a.due_at.isoformat()},
            ))

    try:
        from exams.models import Exam, ExamAttempt
    except Exception:  # pragma: no cover - exams app missing
        return sent

    exams = Exam.objects.filter(
        status=Exam.STATUS_PUBLISHED, closes_at__gt=now, closes_at__lte=until
    )
    for ex in exams:
        done = set(
            ExamAttempt.objects.filter(
                exam=ex, status__in=[ExamAttempt.STATUS_SUBMITTED, ExamAttempt.STATUS_GRADED]
            ).values_list("student_id", flat=True)
        )
        enrollments = CourseEnrollment.objects.filter(
            course_offering_id=ex.course_offering_id, status="active"
        ).select_related("student")
        for e in enrollments:
            if e.student_id in done or not e.student.is_active:
                continue
            sent += int(_remind(
                e.student, "exam_due", ex.pk,
                title=f"Exam closing soon: {ex.title}",
                body=f"Closes {timezone.localtime(ex.closes_at):%d %b %Y, %H:%M}",
                link=f"/exams/{ex.pk}",
                data={"exam_id": ex.pk, "closes_at": ex.closes_at.isoformat()},
            ))
    return sent
