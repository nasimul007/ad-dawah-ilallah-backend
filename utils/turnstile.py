"""
Cloudflare Turnstile server-side verification utility.
"""
import logging

import requests
from django.conf import settings


logger = logging.getLogger(__name__)

TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def verify_turnstile(token: str, remote_ip: str = None) -> bool:
    """
    Verify a Cloudflare Turnstile token with the Cloudflare API.

    Returns True if the token is valid, False otherwise.
    In DEBUG mode with no secret key configured, verification is skipped
    (always passes). In production, a missing secret key or a failed
    verification request both fail CLOSED.
    """
    secret_key = getattr(settings, "CLOUDFLARE_TURNSTILE_SECRET_KEY", "")

    if not secret_key:
        if settings.DEBUG:
            logger.warning(
                "CLOUDFLARE_TURNSTILE_SECRET_KEY is not configured; "
                "skipping Turnstile verification because DEBUG is True."
            )
            return True
        logger.warning(
            "CLOUDFLARE_TURNSTILE_SECRET_KEY is not configured in a "
            "non-DEBUG environment; failing Turnstile verification closed."
        )
        return False

    if not token:
        return False

    payload = {
        'secret': secret_key,
        'response': token,
    }
    if remote_ip:
        payload['remoteip'] = remote_ip

    try:
        resp = requests.post(TURNSTILE_VERIFY_URL, data=payload, timeout=10)
        result = resp.json()
        return result.get('success', False)
    except Exception:
        # If the verification request fails, log it and deny by default
        # unless we're in DEBUG, so a Cloudflare outage fails closed in
        # production while not blocking local development.
        logger.exception("Turnstile verification request failed")
        return settings.DEBUG
