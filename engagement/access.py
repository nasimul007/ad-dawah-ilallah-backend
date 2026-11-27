"""
Access rules for engagement features. Derived from permission codes and
academic relations (enrollments / instructor assignments), never role names.
"""
from django.db.models import Q

from accounts.scoping import SCOPE_INSTITUTION, is_platform_admin, user_scope

ENROLLED_STATUSES = ("active", "completed")
ANNOUNCE_PERMISSION = "ANNOUNCEMENTS_MANAGE"
MODERATE_PERMISSION = "REVIEWS_MODERATE"
# Institution-level authority (admins) - may post institution-wide and to any
# offering of their institution. Instructors only post to offerings they teach.
INSTITUTION_AUTHORITY_PERMISSION = "USER_MANAGEMENT"


def is_institution_staff(user, institution_id):
    """Staff-level (COURSES_VIEW) member of the institution, or platform admin."""
    if is_platform_admin(user):
        return True
    return (
        user_scope(user) == SCOPE_INSTITUTION
        and institution_id is not None
        and user.institution_id == institution_id
    )


def teaches_offering(user, offering):
    from academics.models import CourseInstructor

    if offering is None:
        return False
    if offering.primary_educator_id == user.id or offering.coordinator_id == user.id:
        return True
    return CourseInstructor.objects.filter(course_offering=offering, user=user).exists()


def teaches_course(user, course):
    from academics.models import CourseInstructor

    if course.instructors.filter(pk=user.pk).exists():
        return True
    return CourseInstructor.objects.filter(course_offering__course=course, user=user).exists()


def enrolled_in_course(user, course_id):
    from academics.models import CourseEnrollment

    return CourseEnrollment.objects.filter(
        student=user, course_offering__course_id=course_id, status__in=ENROLLED_STATUSES
    ).exists()


def enrolled_offering_ids(user):
    from academics.models import CourseEnrollment

    return list(
        CourseEnrollment.objects.filter(student=user, status__in=ENROLLED_STATUSES)
        .values_list("course_offering_id", flat=True)
    )


# ---------------------------------------------------------------- announcements

def can_announce_institution(user, institution_id):
    if is_platform_admin(user):
        return True
    return (
        user.has_permission_code(ANNOUNCE_PERMISSION)
        and user.has_permission_code(INSTITUTION_AUTHORITY_PERMISSION)
        and institution_id is not None
        and user.institution_id == institution_id
    )


def can_announce_offering(user, offering):
    if is_platform_admin(user):
        return True
    if not user.has_permission_code(ANNOUNCE_PERMISSION):
        return False
    if offering.institution_id != user.institution_id:
        return False
    return can_announce_institution(user, offering.institution_id) or teaches_offering(user, offering)


def can_edit_announcement(user, ann):
    if is_platform_admin(user):
        return True
    if ann.author_id == user.id and user.has_permission_code(ANNOUNCE_PERMISSION):
        return True
    return can_announce_institution(user, ann.institution_id)


def announcement_staff_view(user):
    """True if the caller sees every announcement in the institution (incl. scheduled)."""
    return is_platform_admin(user) or user.has_permission_code(ANNOUNCE_PERMISSION)


def visible_announcements(user, qs):
    from django.utils import timezone

    if is_platform_admin(user):
        return qs
    qs = qs.filter(institution_id=user.institution_id)
    if announcement_staff_view(user):
        return qs
    return qs.filter(publish_at__lte=timezone.now()).filter(
        Q(course_offering__isnull=True) | Q(course_offering_id__in=enrolled_offering_ids(user))
    )


# ---------------------------------------------------------------- lesson Q&A

def content_course(content):
    return content.module.course


def can_access_content_qa(user, content):
    course = content_course(content)
    if is_institution_staff(user, course.institution_id):
        return True
    if teaches_course(user, course):
        return True
    return enrolled_in_course(user, course.id)


def can_moderate(user, institution_id):
    if is_platform_admin(user):
        return True
    return (
        user.has_permission_code(MODERATE_PERMISSION)
        and institution_id is not None
        and user.institution_id == institution_id
    )


def is_course_staff(user, course):
    """Badge: answers by instructors/staff of this course's institution."""
    return is_institution_staff(user, course.institution_id) or teaches_course(user, course)
