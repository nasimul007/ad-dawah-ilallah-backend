"""
Who may attach files to an entity, and who may download a private file.

Attachment purposes and their `entity_id`:
- assignment_submission  -> Assignment id. Caller must be enrolled in the
  assignment's course offering.
- assignment_instruction -> CourseOffering id (the assignment may not exist
  yet). Caller must be an instructor of that offering.
Platform admins (superuser / super_admin role) may do both.
"""
from accounts.scoping import is_platform_admin

ENROLLED_STATUSES = ("pending", "active", "completed")
STAFF_VIEW_PERMISSION = "COURSES_VIEW"


def _is_offering_instructor(user, offering_id) -> bool:
    from academics.models import CourseInstructor
    return CourseInstructor.objects.filter(course_offering_id=offering_id, user=user).exists()


def _is_enrolled(user, offering_id) -> bool:
    from academics.models import CourseEnrollment
    return CourseEnrollment.objects.filter(
        course_offering_id=offering_id, student=user, status__in=ENROLLED_STATUSES
    ).exists()


def _is_institution_staff(user, offering) -> bool:
    return (
        user.has_permission_code(STAFF_VIEW_PERMISSION)
        and user.institution_id is not None
        and offering.institution_id == user.institution_id
    )


def can_attach_to_entity(user, used_for: str, entity_id: int) -> bool:
    if is_platform_admin(user):
        return True

    from academics.models import Assignment, CourseOffering

    if used_for == "assignment_submission":
        offering_id = (
            Assignment.objects.filter(pk=entity_id)
            .values_list("course_offering_id", flat=True)
            .first()
        )
        return offering_id is not None and _is_enrolled(user, offering_id)

    if used_for == "assignment_instruction":
        return (
            CourseOffering.objects.filter(pk=entity_id).exists()
            and _is_offering_instructor(user, entity_id)
        )

    return False


def can_download(user, file_upload) -> bool:
    if file_upload.owner_id == user.pk or is_platform_admin(user):
        return True

    from academics.models import Assignment, AssignmentSubmission

    if file_upload.used_for == "assignment_submission":
        submission = (
            AssignmentSubmission.objects.filter(attachment=file_upload)
            .select_related("assignment__course_offering")
            .first()
        )
        if submission is None:
            return False
        if submission.student_id == user.pk:
            return True
        offering = submission.assignment.course_offering
        return _is_offering_instructor(user, offering.pk) or _is_institution_staff(user, offering)

    if file_upload.used_for == "assignment_instruction":
        assignment = (
            Assignment.objects.filter(instruction_file=file_upload)
            .select_related("course_offering")
            .first()
        )
        if assignment is None:
            return False
        offering = assignment.course_offering
        return (
            _is_enrolled(user, offering.pk)
            or _is_offering_instructor(user, offering.pk)
            or _is_institution_staff(user, offering)
        )

    return False
