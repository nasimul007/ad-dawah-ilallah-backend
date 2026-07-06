"""
Cloudflare Turnstile server-side verification utility.
"""
import requests
from django.conf import settings


TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def verify_turnstile(token: str, remote_ip: str = None) -> bool:
    """
    Verify a Cloudflare Turnstile token with the Cloudflare API.

    Returns True if the token is valid, False otherwise.
    In DEBUG mode with the Cloudflare test secret key, this always passes.
    """
    secret_key = '0x4AAAAAADqWl0jvLLbdrnwZbKj3wDxlyoY'
    # getattr(settings, 'CLOUDFLARE_TURNSTILE_SECRET_KEY', 
                        
                        #  )

    if not secret_key:
        # If no secret key configured, skip verification in development
        return True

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
        # If the verification request fails, deny by default in production
        return settings.DEBUG
