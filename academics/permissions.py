from rest_framework.permissions import BasePermission

from academics.models import CourseInstructor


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

        if user.is_superuser:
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

        return CourseInstructor.objects.filter(
            course_offering_id=course_offering_id, user=user
        ).exists()

    def has_object_permission(self, request, view, obj):
        if request.method in self.SAFE_METHODS:
            return True

        user = request.user
        if not user or not user.is_authenticated:
            return False

        if user.is_superuser:
            return True

        resolver = getattr(view, "get_course_offering_for_object", None)
        course_offering = resolver(obj) if resolver else getattr(obj, "course_offering", None)

        if course_offering is None:
            return True

        return CourseInstructor.objects.filter(
            course_offering=course_offering, user=user
        ).exists()
