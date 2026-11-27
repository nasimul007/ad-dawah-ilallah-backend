from rest_framework.permissions import BasePermission, SAFE_METHODS

from accounts.scoping import is_platform_admin

COURSE_MANAGE_PERMISSION = "COURSES_MANAGE"


def _is_admin(user) -> bool:
    """
    True for users who manage course content: platform admins (superuser /
    super_admin role) and holders of the COURSES_MANAGE permission.

    Course managers are still confined to their own institution - see
    `_can_manage_course()` and the viewsets' get_queryset().
    `is_staff` deliberately grants nothing here: it only controls access to
    the Django admin site, not the RBAC-governed API.
    """
    if not user or not user.is_authenticated:
        return False
    return is_platform_admin(user) or user.has_permission_code(COURSE_MANAGE_PERMISSION)


def _can_manage_course(user, course) -> bool:
    if is_platform_admin(user):
        return True
    return (
        user.has_permission_code(COURSE_MANAGE_PERMISSION)
        and course is not None
        and user.institution_id is not None
        and course.institution_id == user.institution_id
    )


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


def _course_for(obj):
    """Resolve the academics.Course for a Module or CourseContent."""
    if hasattr(obj, "module"):
        return obj.module.course
    return getattr(obj, "course", None)


class IsActiveEnrolledOrAdmin(BasePermission):
    """
    Permission for Module / CourseContent endpoints.

    - Course managers (COURSES_MANAGE) → full access to courses of their own
      institution; platform admins → everything.
    - Students:
        - Write methods (POST/PUT/PATCH/DELETE) → 403, always.
        - Safe methods (GET/HEAD/OPTIONS):
            - For list endpoints: must pass ?course=<id> and be actively
              enrolled in that course.
            - For detail endpoints: enrollment is checked against the
              object's course.
    """

    message = "You must be actively enrolled in this course to access this content."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        if _is_admin(user):
            # Institution ownership of the target course is enforced on the
            # object (update/delete), in get_queryset (reads) and in the
            # viewsets' perform_create (creates).
            return True

        # Students cannot write
        if request.method not in SAFE_METHODS:
            self.message = "You do not have permission to perform this action."
            return False

        course_id = request.query_params.get("course", None)
        if course_id:
            try:
                return _has_active_enrollment(user, int(course_id))
            except (ValueError, TypeError):
                return False

        module_id = request.query_params.get("module", None)
        if module_id:
            from courses.models import Module
            try:
                module = Module.objects.only("course_id").get(pk=int(module_id))
            except (Module.DoesNotExist, ValueError, TypeError):
                return False
            return _has_active_enrollment(user, module.course_id)

        # Detail endpoints defer to has_object_permission; get_queryset()
        # independently constrains non-admins to enrolled content.
        return True

    def has_object_permission(self, request, view, obj):
        user = request.user
        course = _course_for(obj)

        if _is_admin(user):
            if _can_manage_course(user, course):
                return True
            self.message = "This course belongs to another institution."
            return False

        if request.method not in SAFE_METHODS:
            return False

        if course is None:
            self.message = "Could not determine the course for this resource."
            return False

        return _has_active_enrollment(user, course.pk)
