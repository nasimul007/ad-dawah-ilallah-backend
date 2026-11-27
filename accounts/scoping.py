"""
Data-scope resolution for the academics/LMS endpoints.

Every queryset that exposes institution data asks `user_scope(user)` which
slice of data the caller may see. The answer is derived from *permissions*,
never from role display names, so renaming a role can't silently widen or
narrow access.

- SCOPE_ALL:         Django superuser or `super_admin` role - every institution.
- SCOPE_INSTITUTION: holds the staff-level `COURSES_VIEW` permission - all data
                     inside their own institution (and none if they have no
                     institution).
- SCOPE_LEARNER:     anyone else (typically the student role with
                     `LEARNER_ACCESS`) - only rows tied to their own
                     enrollments / submissions / attendance.
"""

SCOPE_ALL = "all"
SCOPE_INSTITUTION = "institution"
SCOPE_LEARNER = "learner"

STAFF_VIEW_PERMISSION = "COURSES_VIEW"
LEARNER_PERMISSION = "LEARNER_ACCESS"


def user_scope(user, staff_permission: str = STAFF_VIEW_PERMISSION) -> str:
    if user.is_superuser or getattr(user, "is_super_admin", False):
        return SCOPE_ALL
    if user.has_permission_code(staff_permission):
        return SCOPE_INSTITUTION
    return SCOPE_LEARNER


def is_platform_admin(user) -> bool:
    return bool(
        user
        and user.is_authenticated
        and (user.is_superuser or getattr(user, "is_super_admin", False))
    )


def same_institution(user, institution_id) -> bool:
    """True if `institution_id` is within the caller's reach."""
    if is_platform_admin(user):
        return True
    return institution_id is not None and institution_id == user.institution_id
