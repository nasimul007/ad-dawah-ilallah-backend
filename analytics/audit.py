"""Public API for writing audit entries. Safe to call from any app."""
import logging

logger = logging.getLogger(__name__)


def _client_ip(request):
    if request is None:
        return None
    try:
        from accounts.auth_views import _client_ip as get_client_ip  # trusted-proxy aware
        return get_client_ip(request)
    except Exception:
        return request.META.get("REMOTE_ADDR")


def log_action(actor, action, target=None, summary="", changes=None, request=None, institution=None):
    """Record an audit entry. Never raises."""
    from .models import AuditLog

    try:
        if institution is None:
            institution = getattr(target, "institution", None) or getattr(actor, "institution", None)
        AuditLog.objects.create(
            actor=actor if getattr(actor, "is_authenticated", False) else None,
            institution=institution if getattr(institution, "pk", None) else None,
            action=action[:60],
            target_type=(target._meta.label_lower if target is not None and hasattr(target, "_meta") else "")[:60],
            target_id=str(getattr(target, "pk", "") or "")[:64],
            summary=(summary or "")[:300],
            changes=changes or {},
            ip_address=_client_ip(request),
        )
    except Exception:  # pragma: no cover - defensive
        logger.exception("audit log_action failed: %s", action)
