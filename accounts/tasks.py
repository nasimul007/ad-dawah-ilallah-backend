"""
Celery tasks for the accounts app.

These run in background workers so that request/response timing never depends
on an external service (SMTP in particular - see send_password_reset_email).
"""
import logging

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=30,
    retry_backoff_max=900,
    retry_jitter=True,
    max_retries=3,
)
def send_password_reset_email(self, user_id: int, reset_link: str):
    """
    Send a password reset link to a single user.

    Kept out of the request cycle deliberately: sending inline makes a
    registered address take an SMTP round-trip while an unknown address
    returns instantly, which leaks whether an email exists despite the
    generic response body.

    Args:
        user_id: PK of the User the link was generated for
        reset_link: fully-built frontend reset URL (uid + token)
    """
    from accounts.models import User

    try:
        user = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        logger.warning("Password reset email skipped: user %s not found", user_id)
        return {'status': 'user_not_found'}

    if not user.is_active:
        logger.info("Password reset email skipped: user %s is inactive", user_id)
        return {'status': 'inactive'}

    if not user.email:
        logger.info("Password reset email skipped: user %s has no email", user_id)
        return {'status': 'no_email'}

    send_mail(
        subject="Reset your password",
        message=(
            f"Hi {user.full_name},\n\n"
            f"Click the link below to reset your password:\n{reset_link}\n\n"
            "If you did not request this, you can safely ignore this email."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )

    logger.info("Password reset email sent to user %s", user_id)
    return {'status': 'sent'}


@shared_task
def flush_expired_tokens():
    """
    Delete expired rows from the SimpleJWT blacklist tables.

    With ROTATE_REFRESH_TOKENS + BLACKLIST_AFTER_ROTATION every refresh writes
    an OutstandingToken and a BlacklistedToken row, so these tables grow with
    every request unless they are pruned. Rows whose token has already expired
    can never be presented again, so they are safe to drop.

    Scheduled daily by CELERY_BEAT_SCHEDULE['flush-expired-jwt-blacklist'];
    the task name must stay 'accounts.tasks.flush_expired_tokens'.
    """
    from rest_framework_simplejwt.token_blacklist.models import (
        BlacklistedToken,
        OutstandingToken,
    )

    now = timezone.now()

    try:
        blacklisted_deleted, _ = BlacklistedToken.objects.filter(
            token__expires_at__lt=now
        ).delete()

        outstanding_deleted, _ = OutstandingToken.objects.filter(
            expires_at__lt=now
        ).delete()
    except Exception as exc:
        logger.error("Failed to flush expired JWT blacklist rows: %s", exc)
        raise

    logger.info(
        "Flushed expired JWT tokens: %s blacklisted, %s outstanding",
        blacklisted_deleted,
        outstanding_deleted,
    )

    return {
        'blacklisted_deleted': blacklisted_deleted,
        'outstanding_deleted': outstanding_deleted,
    }
