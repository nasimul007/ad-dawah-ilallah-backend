"""Public API for creating notifications. Safe to call from any app."""
import logging
import threading

from django.conf import settings
from django.db import transaction

logger = logging.getLogger(__name__)


def notify(recipients, kind, title, body="", link="", data=None, email=False):
    """
    Create one in-app notification per recipient (a user or iterable of users).

    `email=True` additionally queues an email (engagement.tasks), sent after
    the surrounding transaction commits, for recipients whose
    NotificationPreference allows email for this kind. In-app notifications
    are always created. Never raises: a failed notification must not break
    the action that triggered it.
    """
    from .models import Notification

    if recipients is None:
        return []
    if not isinstance(recipients, (list, tuple, set)) and not hasattr(recipients, "__iter__"):
        recipients = [recipients]
    try:
        objs = Notification.objects.bulk_create(
            [
                Notification(
                    recipient=u, kind=kind, title=title[:200], body=body or "",
                    link=link or "", data=data or {},
                )
                for u in recipients
                if u is not None
            ]
        )
    except Exception:  # pragma: no cover - defensive
        logger.exception("notify() failed for kind=%s", kind)
        return []

    if email and objs:
        ids = _email_allowed_ids(objs, kind)

        def _send():
            try:
                from .tasks import send_notification_emails
                send_notification_emails.apply_async((ids,), retry=False)
            except Exception:
                logger.exception("could not queue notification emails")

        def _queue():
            # Hand off to the broker in the background: if it's slow or down, the
            # web request that triggered the notification must not wait for it.
            if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
                _send()
            else:
                threading.Thread(target=_send, daemon=True).start()

        if ids:
            transaction.on_commit(_queue)
    return objs


def _email_allowed_ids(objs, kind):
    """Ids of the created notifications whose recipient wants email for `kind`."""
    from .models import NotificationPreference

    try:
        user_ids = {o.recipient_id for o in objs}
        prefs = {
            p.user_id: p for p in NotificationPreference.objects.filter(user_id__in=user_ids)
        }
        return [
            o.pk for o in objs
            if o.pk and (o.recipient_id not in prefs or prefs[o.recipient_id].allows_email(kind))
        ]
    except Exception:  # pragma: no cover - defensive
        logger.exception("could not read notification preferences")
        return [o.pk for o in objs if o.pk]
