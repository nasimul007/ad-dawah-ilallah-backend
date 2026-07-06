from rest_framework.permissions import BasePermission, SAFE_METHODS


def _is_admin(user) -> bool:
    """True for superusers, staff, or users with the super_admin role."""
    if user.is_superuser or user.is_staff:
        return True
    if hasattr(user, "is_super_admin") and user.is_super_admin:
        return True
    return False


def _has_active_enrollment(user, course_id: int) -> bool:
    """
    Returns True if the user has an ACTIVE CourseEnrollment
    in any offering of the given course.
    """
    from academics.models import CourseEnrollment
    return CourseEnrollment.objects.filter(
        student=user,
        course_offering__course_id=course_id,
        status="active",
    ).exists()


class IsActiveEnrolledOrAdmin(BasePermission):
    """
    Permission for Module / CourseContent endpoints.

    - Admin / staff / super_admin → full access (all HTTP methods).
    - Students:
        - Write methods (POST/PUT/PATCH/DELETE) → 403, always.
        - Safe methods (GET/HEAD/OPTIONS):
            - For list endpoints: must pass ?course=<id> and be actively
              enrolled in that course.
            - For detail endpoints: enrollment is checked against the
              object's course (resolved via object.course_id or
              object.module.course_id).
    """

    message = "You must be actively enrolled in this course to access this content."

    # ──────────────────── has_permission (list / non-object actions) ─────────

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        if _is_admin(user):
            return True

        # Students cannot write
        if request.method not in SAFE_METHODS:
            self.message = "You do not have permission to perform this action."
            return False

        # For list endpoints, validate via ?course=<id>
        course_id = request.query_params.get("course", None)
        if course_id:
            try:
                return _has_active_enrollment(user, int(course_id))
            except (ValueError, TypeError):
                return False

        # For detail endpoints (retrieve/contents action), defer to has_object_permission
        return True

    # ──────────────────── has_object_permission (detail / action views) ──────

    def has_object_permission(self, request, view, obj):
        user = request.user

        if _is_admin(user):
            return True

        if request.method not in SAFE_METHODS:
            return False

        # Resolve course_id from the object
        course_id = None
        if hasattr(obj, "course_id"):          # Module
            course_id = obj.course_id
        elif hasattr(obj, "module"):            # CourseContent
            try:
                course_id = obj.module.course_id
            except Exception:
                pass

        if course_id is None:
            self.message = "Could not determine the course for this resource."
            return False

        return _has_active_enrollment(user, course_id)
