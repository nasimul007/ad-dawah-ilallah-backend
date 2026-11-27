from rest_framework.permissions import BasePermission

from academics.models import CourseInstructor, CourseOffering


OFFERINGS_MANAGE_ALL = "OFFERINGS_MANAGE_ALL"


def _manages_institution_offering(user, institution_id):
    """Institution managers may act on any offering of their own institution."""
    return (
        institution_id is not None
        and institution_id == getattr(user, "institution_id", None)
        and user.has_permission_code(OFFERINGS_MANAGE_ALL)
    )


class IsCourseOfferingInstructor(BasePermission):
    """
    Restricts write operations (POST/PUT/PATCH/DELETE) on resources tied to a
    `CourseOffering` to users who are an assigned instructor of that offering.
    Superusers always pass. Read-only (safe) methods always pass here - other
    permission classes on the view are responsible for read access control.

    Views using this permission may implement:

    - `get_course_offering_id_for_create(request)` -> resolve the target
      `CourseOffering` id from the incoming request data, for POST/create.
      Return `None` if it can't be resolved here (the check is skipped and
      left to serializer-level validation).

    - `get_course_offering_for_object(obj)` -> resolve the `CourseOffering`
      instance from an existing object, for PUT/PATCH/DELETE. Defaults to
      `obj.course_offering` if not implemented.
    """

    SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

    def has_permission(self, request, view):
        if request.method in self.SAFE_METHODS:
            return True

        user = request.user
        if not user or not user.is_authenticated:
            return False

        if user.is_superuser or getattr(user, "is_super_admin", False):
            return True

        # Object-level checks (update/delete) are handled in
        # has_object_permission; only resolve create-time ownership here.
        if view.action != "create":
            return True

        resolver = getattr(view, "get_course_offering_id_for_create", None)
        if resolver is None:
            return True

        course_offering_id = resolver(request)
        if course_offering_id is None:
            return True

        if CourseInstructor.objects.filter(course_offering_id=course_offering_id, user=user).exists():
            return True
        institution_id = (
            CourseOffering.objects.filter(pk=course_offering_id).values_list("institution_id", flat=True).first()
        )
        return _manages_institution_offering(user, institution_id)

    def has_object_permission(self, request, view, obj):
        if request.method in self.SAFE_METHODS:
            return True

        user = request.user
        if not user or not user.is_authenticated:
            return False

        if user.is_superuser or getattr(user, "is_super_admin", False):
            return True

        resolver = getattr(view, "get_course_offering_for_object", None)
        course_offering = resolver(obj) if resolver else getattr(obj, "course_offering", None)

        if course_offering is None:
            return True

        if CourseInstructor.objects.filter(course_offering=course_offering, user=user).exists():
            return True
        return _manages_institution_offering(user, course_offering.institution_id)
