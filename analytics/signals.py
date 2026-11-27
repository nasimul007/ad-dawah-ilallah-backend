"""
Audit receivers for account changes that happen anywhere (API, admin, shell):
role assignment changes and account activation / deactivation.

The acting user isn't known at the model layer, so these entries have no
actor; views that change roles may still log their own richer entry.
"""
from django.contrib.auth import get_user_model
from django.db.models.signals import m2m_changed, post_save, pre_save
from django.dispatch import receiver

from .audit import log_action

User = get_user_model()


def _role_codes(pks):
    from accounts.models import Role

    return sorted(Role.objects.filter(pk__in=pks).values_list("code", flat=True))


@receiver(m2m_changed, sender=User.roles.through, dispatch_uid="analytics_audit_user_roles")
def audit_user_roles(sender, instance, action, reverse, pk_set, **kwargs):
    if action not in ("post_add", "post_remove", "pre_clear"):
        return
    try:
        if not reverse:
            user = instance
            if action == "pre_clear":
                pks = set(user.roles.values_list("pk", flat=True))
                if not pks:
                    return
                changes = {"removed": _role_codes(pks)}
            elif not pk_set:
                return
            else:
                key = "added" if action == "post_add" else "removed"
                changes = {key: _role_codes(pk_set)}
            log_action(
                None, "user.role_change", target=user,
                summary=f"Roles changed for {user.username}", changes=changes,
                institution=user.institution,
            )
        else:
            # Role-side change (role.users.add(...)): one entry per affected user.
            role = instance
            if action == "pre_clear":
                users = list(role.users.all())
            elif not pk_set:
                return
            else:
                users = list(User.objects.filter(pk__in=pk_set))
            key = "added" if action == "post_add" else "removed"
            for user in users:
                log_action(
                    None, "user.role_change", target=user,
                    summary=f"Roles changed for {user.username}", changes={key: [role.code]},
                    institution=user.institution,
                )
    except Exception:  # pragma: no cover - auditing must never break the write
        pass


@receiver(pre_save, sender=User, dispatch_uid="analytics_audit_user_active_pre")
def remember_active_flag(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or not instance.pk:
        return
    if update_fields is not None and "is_active" not in update_fields:
        return
    try:
        instance._audit_prev_active = (
            User.objects.filter(pk=instance.pk).values_list("is_active", flat=True).first()
        )
    except Exception:  # pragma: no cover
        instance._audit_prev_active = None


@receiver(post_save, sender=User, dispatch_uid="analytics_audit_user_active_post")
def audit_user_active(sender, instance, created, raw=False, **kwargs):
    if raw or created:
        return
    prev = getattr(instance, "_audit_prev_active", None)
    instance._audit_prev_active = None
    if prev is None or prev == instance.is_active:
        return
    log_action(
        None,
        "user.activate" if instance.is_active else "user.deactivate",
        target=instance,
        summary=f"{instance.username} {'activated' if instance.is_active else 'deactivated'}",
        changes={"is_active": [prev, instance.is_active]},
        institution=instance.institution,
    )
