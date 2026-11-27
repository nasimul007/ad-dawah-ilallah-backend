import logging

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.models import User
from accounts.serializers import ForgotPasswordSerializer, ResetPasswordSerializer
from accounts.tasks import send_password_reset_email

logger = logging.getLogger(__name__)


class ForgotPasswordView(APIView):
    """
    Start a password reset.

    Always returns the same generic 200 whether or not the address exists.
    Mail is dispatched to Celery so the response time does not depend on an
    SMTP round-trip - a timing difference would leak which emails are
    registered and defeat the generic body.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "password_reset"

    def post(self, request, *args, **kwargs):
        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]

        # User.email is not unique, so the same address may be attached to
        # several accounts. Mail every ACTIVE match rather than an arbitrary
        # one; inactive accounts are skipped entirely.
        users = User.objects.filter(email__iexact=email, is_active=True)

        for user in users:
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            reset_link = f"{settings.FRONTEND_URL}/reset-password?uid={uid}&token={token}"

            try:
                send_password_reset_email.delay(user.pk, reset_link)
            except Exception as exc:
                # Broker down / misconfigured. Log it, but never surface it -
                # the response must stay identical in every branch.
                logger.error(
                    "Failed to queue password reset email for user %s: %s",
                    user.pk,
                    exc,
                )

        # Always respond the same way so we don't leak which emails are registered.
        return Response(
            {"detail": "If an account with that email exists, a password reset link has been sent."},
            status=status.HTTP_200_OK,
        )


class ResetPasswordView(APIView):
    """
    Complete a password reset and terminate every existing session for the
    account, so a reset following a compromise actually locks the attacker out.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "password_reset"

    def post(self, request, *args, **kwargs):
        serializer = ResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        uid = serializer.validated_data["uid"]
        token = serializer.validated_data["token"]
        new_password = serializer.validated_data["new_password"]

        try:
            user_id = force_str(urlsafe_base64_decode(uid))
            user = User.objects.get(pk=user_id)
        except (User.DoesNotExist, ValueError, TypeError, OverflowError):
            return Response(
                {"detail": "Invalid reset link."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not user.is_active:
            # Same generic message - don't confirm the account exists.
            return Response(
                {"detail": "Invalid reset link."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not default_token_generator.check_token(user, token):
            return Response(
                {"detail": "Invalid or expired reset link."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(new_password)
        user.save(update_fields=["password"])

        self._revoke_outstanding_sessions(user)

        return Response(
            {"detail": "Password has been reset successfully."},
            status=status.HTTP_200_OK,
        )

    def _revoke_outstanding_sessions(self, user):
        """
        Blacklist every refresh token still outstanding for this user.

        Best effort: a failure here must not turn a successful password reset
        into an error for the user.
        """
        try:
            from rest_framework_simplejwt.token_blacklist.models import (
                BlacklistedToken,
                OutstandingToken,
            )

            for outstanding in OutstandingToken.objects.filter(user=user):
                BlacklistedToken.objects.get_or_create(token=outstanding)
        except Exception as exc:
            logger.error(
                "Failed to blacklist outstanding tokens for user %s after password reset: %s",
                user.pk,
                exc,
            )
