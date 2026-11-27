"""
Origin-based CSRF defence for cookie-authenticated API requests.

WHY THIS EXISTS
---------------
This API authenticates from an HttpOnly cookie (see
``accounts.authentication.CookieJWTAuthentication``). Cookies are attached by
the browser automatically on cross-site requests, which is exactly the
condition CSRF exploits.

Django's CsrfViewMiddleware does not help here: DRF exempts every APIView from
it and re-applies the check only inside ``SessionAuthentication``. We do not
use SessionAuthentication, so **no CSRF check runs at all** on this API today.

Right now ``AUTH_COOKIE_SAMESITE`` defaults to ``Lax``, which incidentally
blocks cross-site POST/PUT/PATCH/DELETE. The moment that is relaxed to
``None`` - which is required as soon as the frontend is served from a
different site than the API - every state-changing endpoint becomes
CSRF-able. This permission class is the replacement defence.

HOW IT WORKS
------------
For unsafe methods on a request that was authenticated via the auth cookie, we
require the ``Origin`` header (falling back to the origin part of ``Referer``)
to be present and to match one of ``settings.CORS_ALLOWED_ORIGINS`` or
``settings.CSRF_TRUSTED_ORIGINS``. Browsers set ``Origin`` on every
state-changing cross-origin request and forbid pages from forging it, so an
attacker's page cannot satisfy this check.

Requests that are not cookie-authenticated (anonymous public reads, public
registration, Bearer-token API clients) pass straight through - there is no
ambient credential to abuse, so there is nothing to protect against.

DO NOT REMOVE THIS if SameSite is relaxed. It is the only CSRF protection on
the API.

WIRING
------
The enforcement point is ``CsrfCookieAuthMiddleware``, already listed in
``config/settings.py``'s ``MIDDLEWARE``. Middleware rather than a permission
class, deliberately: almost every viewset in this codebase sets its own
``permission_classes`` and therefore does NOT inherit
``DEFAULT_PERMISSION_CLASSES``, so a permission class would have to be added by
hand to each view and would silently fail to cover any view added later.
Middleware cannot be opted out of by accident.

``CsrfProtectedIfCookieAuth`` is kept below for the case where a single view
needs the check expressed as a permission (it shares the same logic), but it is
not required while the middleware is installed.
"""

import logging
from urllib.parse import urlsplit

from django.conf import settings
from django.http import JsonResponse
from rest_framework.permissions import BasePermission

logger = logging.getLogger(__name__)

SAFE_METHODS = ("GET", "HEAD", "OPTIONS", "TRACE")

# Only the JSON API is covered. The Django admin is deliberately excluded: it
# uses session auth and is already protected by Django's own
# CsrfViewMiddleware, and its own origin is not necessarily in the frontend
# allowlist - enforcing here would lock admin login out.
PROTECTED_PATH_PREFIX = "/api/"


def _trusted_origins() -> set:
    """
    Union of the CORS and CSRF allowlists, normalised to bare origins.

    ``CSRF_TRUSTED_ORIGINS`` entries may contain a wildcard host
    (``https://*.example.com``); those are handled as a suffix match below.
    """
    origins = set()
    for value in list(getattr(settings, "CORS_ALLOWED_ORIGINS", []) or []):
        origins.add(value.rstrip("/"))
    for value in list(getattr(settings, "CSRF_TRUSTED_ORIGINS", []) or []):
        origins.add(value.rstrip("/"))
    return origins


def _origin_matches(origin: str, allowed: str) -> bool:
    if origin == allowed:
        return True

    # Support the "https://*.example.com" form used by CSRF_TRUSTED_ORIGINS.
    if "://*." in allowed:
        scheme, _, host = allowed.partition("://")
        suffix = host[1:]  # drop the leading "*", keep ".example.com"
        candidate = urlsplit(origin)
        return candidate.scheme == scheme and candidate.netloc.endswith(suffix)

    return False


class CsrfProtectedIfCookieAuth(BasePermission):
    """
    Reject unsafe, cookie-authenticated requests that do not carry a trusted
    Origin (or Referer) header.

    Read the module docstring before removing or relaxing this.
    """

    message = "CSRF check failed: missing or untrusted Origin header."

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return True

        # Only requests riding on the auth cookie are exposed to CSRF.
        if not _is_cookie_authenticated(request):
            return True

        return origin_is_trusted(request)


def _is_cookie_authenticated(request) -> bool:
    """
    True when the request carries ambient cookie credentials.

    We check for the cookie itself rather than the resolved authenticator, so
    an expired-but-present cookie on a partially authenticated request is still
    treated as ambient credentials.
    """
    cookie_name = getattr(settings, "AUTH_COOKIE_ACCESS_NAME", "access_token")
    if request.COOKIES.get(cookie_name):
        return True

    # Session cookies (Django admin / browsable API) are ambient credentials too.
    session_cookie = getattr(settings, "SESSION_COOKIE_NAME", "sessionid")
    return bool(request.COOKIES.get(session_cookie))


def _same_origin_as_request(request, origin: str) -> bool:
    """
    True when the request originated from the API's own origin.

    Covers the DRF browsable API and any server-rendered page served from this
    host posting back to itself. Same-origin requests are not CSRF by
    definition, and the API's own origin is not necessarily present in the
    frontend allowlist.
    """
    try:
        own = urlsplit(request.build_absolute_uri("/"))
    except Exception:
        return False
    return origin == f"{own.scheme}://{own.netloc}"


def _request_origin(request) -> str:
    """The request's Origin, falling back to the origin part of Referer."""
    origin = request.META.get("HTTP_ORIGIN")
    if origin:
        return origin.rstrip("/")

    referer = request.META.get("HTTP_REFERER")
    if not referer:
        return ""

    parts = urlsplit(referer)
    if not parts.scheme or not parts.netloc:
        return ""
    return f"{parts.scheme}://{parts.netloc}"


def origin_is_trusted(request) -> bool:
    """Shared decision used by both the middleware and the permission class."""
    origin = _request_origin(request)
    if not origin:
        # A browser always sends Origin on a cross-site state-changing
        # request. Its absence on a cookie-authenticated write is not
        # something a legitimate frontend produces, so refuse.
        return False

    if _same_origin_as_request(request, origin):
        return True

    return any(_origin_matches(origin, allowed) for allowed in _trusted_origins())


class CsrfCookieAuthMiddleware:
    """
    Enforce an Origin check on unsafe, cookie-authenticated API requests.

    This is the API's only CSRF protection - see the module docstring for why
    Django's and DRF's built-in checks do not apply here.

    Scope, deliberately narrow so it cannot break unrelated flows:
      - only paths under ``/api/``
      - only unsafe methods (POST/PUT/PATCH/DELETE)
      - only when the auth cookie is actually present

    An anonymous public POST (registration, the public form endpoints) carries
    no auth cookie and passes straight through: there is no ambient credential
    for an attacker to leverage, so there is nothing to defend.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if self._needs_check(request) and not origin_is_trusted(request):
            logger.warning(
                "Blocked cookie-authenticated %s %s: untrusted origin %r",
                request.method,
                request.path,
                _request_origin(request) or "<missing>",
            )
            return JsonResponse(
                {"detail": "CSRF check failed: missing or untrusted Origin header."},
                status=403,
            )

        return self.get_response(request)

    @staticmethod
    def _needs_check(request) -> bool:
        if request.method in SAFE_METHODS:
            return False

        if not request.path.startswith(PROTECTED_PATH_PREFIX):
            return False

        cookie_name = getattr(settings, "AUTH_COOKIE_ACCESS_NAME", "access_token")
        return bool(request.COOKIES.get(cookie_name))
