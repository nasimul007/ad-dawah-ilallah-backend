import logging
from datetime import timedelta

from django.conf import settings
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from .auth_serializers import AdDawahTokenObtainPairSerializer
from utils.turnstile import verify_turnstile

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Cookie helpers
#
# Every cookie attribute is read from settings so the `set` and the `delete`
# calls can never drift apart. A delete_cookie() whose domain/path/samesite
# differ from the original set_cookie() does NOT clear the cookie in the
# browser - it just writes a second, differently-scoped cookie - so both
# directions must go through these helpers.
# ---------------------------------------------------------------------------

def _lifetime_seconds(lifetime) -> int:
    """Normalise a SimpleJWT lifetime setting into whole seconds."""
    if isinstance(lifetime, timedelta):
        return int(lifetime.total_seconds())
    return int(lifetime)


def _cookie_kwargs() -> dict:
    """Shared scope attributes for every auth cookie we issue."""
    return {
        "domain": settings.AUTH_COOKIE_DOMAIN,
        "path": settings.AUTH_COOKIE_PATH,
        "samesite": settings.AUTH_COOKIE_SAMESITE,
        "secure": settings.AUTH_COOKIE_SECURE,
    }


def _set_auth_cookies(response, access=None, refresh=None):
    """
    Write the auth cookies onto `response`.

    - access token  -> HttpOnly cookie, access-token lifetime
    - refresh token -> HttpOnly cookie, refresh-token lifetime (optional)
    - flag cookie   -> readable by JS, refresh-token lifetime

    The flag cookie carries no secret. It exists purely so the Next.js
    middleware can gate protected routes without being able to read the
    HttpOnly token cookies.
    """
    scope = _cookie_kwargs()
    refresh_max_age = _lifetime_seconds(api_settings.REFRESH_TOKEN_LIFETIME)

    if access is not None:
        response.set_cookie(
            key=settings.AUTH_COOKIE_ACCESS_NAME,
            value=str(access),
            max_age=_lifetime_seconds(api_settings.ACCESS_TOKEN_LIFETIME),
            httponly=True,
            **scope,
        )

    if refresh is not None:
        response.set_cookie(
            key=settings.AUTH_COOKIE_REFRESH_NAME,
            value=str(refresh),
            max_age=refresh_max_age,
            httponly=True,
            **scope,
        )

    # Non-sensitive, JS-readable flag the frontend middleware gates on.
    response.set_cookie(
        key=settings.AUTH_FLAG_COOKIE_NAME,
        value="1",
        max_age=refresh_max_age,
        httponly=False,
        **scope,
    )

    return response


def _clear_auth_cookies(response):
    """
    Remove every auth cookie, using exactly the same scope they were set with.
    """
    scope = _cookie_kwargs()

    for name in (
        settings.AUTH_COOKIE_ACCESS_NAME,
        settings.AUTH_COOKIE_REFRESH_NAME,
        settings.AUTH_FLAG_COOKIE_NAME,
    ):
        response.delete_cookie(
            key=name,
            domain=scope["domain"],
            path=scope["path"],
            samesite=scope["samesite"],
        )

    return response


def _client_ip(request) -> str:
    """
    Best-effort client IP.

    X-Forwarded-For is client-controlled: a caller can prepend any value.
    Only the entries appended by our own proxies are trustworthy, so we take
    the address TRUSTED_PROXY_COUNT hops from the right. With no trusted
    proxies configured, the header is ignored entirely.
    """
    trusted = getattr(settings, "TRUSTED_PROXY_COUNT", 0)
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if trusted > 0 and forwarded:
        chain = [part.strip() for part in forwarded.split(",") if part.strip()]
        if len(chain) >= trusted:
            return chain[-trusted]
    return request.META.get("REMOTE_ADDR", "")


class LoginView(TokenObtainPairView):
    """
    Authenticate a user and issue the auth cookies.

    Tokens are never returned in the response body - only the user payload -
    so JavaScript cannot read them.
    """

    permission_classes = [AllowAny]
    serializer_class = AdDawahTokenObtainPairSerializer
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def post(self, request, *args, **kwargs):
        # Verify Cloudflare Turnstile token
        turnstile_token = request.data.get('cf_turnstile_response', '')
        if not verify_turnstile(turnstile_token, _client_ip(request)):
            return Response(
                {"detail": "Security verification failed. Please complete the challenge."},
                status=status.HTTP_400_BAD_REQUEST
            )

        serializer = self.get_serializer(data=request.data)

        # Only genuine credential failures become a 401. Anything else (a dead
        # database, a bug in the serializer) must propagate as a 500 rather
        # than masquerading as "invalid credentials".
        try:
            serializer.is_valid(raise_exception=True)
        except (AuthenticationFailed, ValidationError):
            return Response(
                {"detail": "Invalid credentials."},
                status=status.HTTP_401_UNAUTHORIZED
            )

        access_token = serializer.validated_data.get('access')
        refresh_token = serializer.validated_data.get('refresh')
        user_data = serializer.validated_data.get('user')

        response = Response(
            {"user": user_data},
            status=status.HTTP_200_OK
        )

        return _set_auth_cookies(response, access=access_token, refresh=refresh_token)


class RefreshTokenView(TokenRefreshView):
    """
    Exchange the refresh cookie for a new access cookie.

    ROTATE_REFRESH_TOKENS is enabled, so the serializer hands back a brand new
    refresh token and blacklists the one that was submitted. The new one MUST
    be written back to the browser, otherwise the client keeps a blacklisted
    token and is logged out on its next refresh.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "refresh"

    def post(self, request, *args, **kwargs):
        refresh_token = request.COOKIES.get(settings.AUTH_COOKIE_REFRESH_NAME)

        if not refresh_token:
            return Response(
                {"detail": "Refresh token not found in cookies."},
                status=status.HTTP_401_UNAUTHORIZED
            )

        serializer = self.get_serializer(data={'refresh': refresh_token})

        try:
            serializer.is_valid(raise_exception=True)
        except (AuthenticationFailed, ValidationError, TokenError):
            response = Response(
                {"detail": "Invalid or expired refresh token."},
                status=status.HTTP_401_UNAUTHORIZED
            )
            # The stored token is unusable - drop it so the client stops
            # retrying with it and the frontend flag reflects reality.
            return _clear_auth_cookies(response)

        access_token = serializer.validated_data.get('access')
        # Present only while ROTATE_REFRESH_TOKENS is on.
        new_refresh_token = serializer.validated_data.get('refresh')

        response = Response(
            {"detail": "Token refreshed successfully."},
            status=status.HTTP_200_OK
        )

        return _set_auth_cookies(
            response,
            access=access_token,
            refresh=new_refresh_token,
        )


class LogoutView(APIView):
    """
    Revoke the current session and clear the auth cookies.

    Stays AllowAny: a client with an expired access token must still be able
    to log out cleanly.
    """

    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        raw_refresh = request.COOKIES.get(settings.AUTH_COOKIE_REFRESH_NAME)

        if raw_refresh:
            try:
                RefreshToken(raw_refresh).blacklist()
            except (TokenError, AttributeError) as exc:
                # Already expired, already blacklisted or malformed - the
                # session is dead either way, so logout still succeeds.
                logger.debug("Logout could not blacklist refresh token: %s", exc)

        response = Response(
            {"detail": "Successfully logged out."},
            status=status.HTTP_200_OK
        )

        return _clear_auth_cookies(response)
