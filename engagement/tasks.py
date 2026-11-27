import logging

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task(ignore_result=True)
def send_notification_emails(notification_ids):
    from .models import Notification

    qs = Notification.objects.filter(pk__in=notification_ids, emailed_at__isnull=True).select_related("recipient")
    for n in qs:
        if not n.recipient.email:
            continue
        link = f"{settings.FRONTEND_URL}{n.link}" if n.link else settings.FRONTEND_URL
        try:
            send_mail(n.title, f"{n.body}\n\n{link}".strip(), settings.DEFAULT_FROM_EMAIL, [n.recipient.email])
            n.emailed_at = timezone.now()
            n.save(update_fields=["emailed_at"])
        except Exception:
            logger.exception("email for notification %s failed", n.pk)


@shared_task(ignore_result=True)
def send_due_reminders():
    from .jobs import send_due_reminders as run

    return run()


@shared_task(ignore_result=True)
def publish_scheduled_announcements():
    from .jobs import publish_scheduled_announcements as run

    return run()
