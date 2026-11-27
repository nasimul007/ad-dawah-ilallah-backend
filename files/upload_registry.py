"""
Registries describing the allowed upload "purposes"/"used_for" values.

Two kinds of upload are supported:
- FK-backed attachments (create a `FileUpload` row) - see ATTACHMENT_PURPOSES.
- Direct-URL-field images (stateless, no `FileUpload` row) - see IMAGE_PURPOSES.
"""
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass
class AttachmentPurpose:
    prefix: str
    max_size: int
    allowed_mime_prefixes: Optional[list] = None  # None = any mime type allowed


@dataclass
class ImagePurpose:
    prefix: str
    max_size: int
    check_permission: Callable[[object], bool]
    allowed_mime_prefixes: Optional[list] = None


ATTACHMENT_PURPOSES = {
    "assignment_submission": AttachmentPurpose(
        prefix="assignment_submissions",
        max_size=25 * 1024 * 1024,
    ),
    "assignment_instruction": AttachmentPurpose(
        prefix="assignment_instructions",
        max_size=25 * 1024 * 1024,
    ),
}


def _is_admin(user) -> bool:
    """Public-site (CMS) image uploads need the CONTENT_MANAGE permission."""
    from accounts.permissions import can_manage_content
    return can_manage_content(user)


def _can_manage_courses(user) -> bool:
    return bool(
        user and user.is_authenticated and hasattr(user, "has_permission_code")
        and user.has_permission_code("COURSES_MANAGE")
    )


IMAGE_PURPOSES = {
    "activity_cover": ImagePurpose(
        prefix="activities/covers",
        max_size=5 * 1024 * 1024,
        check_permission=_is_admin,
        allowed_mime_prefixes=["image/"],
    ),
    "news_cover": ImagePurpose(
        prefix="news/covers",
        max_size=5 * 1024 * 1024,
        check_permission=_is_admin,
        allowed_mime_prefixes=["image/"],
    ),
    "branch_cover": ImagePurpose(
        prefix="branches/covers",
        max_size=5 * 1024 * 1024,
        check_permission=_is_admin,
        allowed_mime_prefixes=["image/"],
    ),
    "public_course_thumbnail": ImagePurpose(
        prefix="public_courses/thumbnails",
        max_size=5 * 1024 * 1024,
        check_permission=_is_admin,
        allowed_mime_prefixes=["image/"],
    ),
    "course_thumbnail": ImagePurpose(
        prefix="courses/thumbnails",
        max_size=5 * 1024 * 1024,
        check_permission=_can_manage_courses,
        allowed_mime_prefixes=["image/"],
    ),
}


def validate_mime(content_type: str, allowed_prefixes: Optional[list]) -> bool:
    if not allowed_prefixes:
        return True
    return any(content_type.startswith(p) for p in allowed_prefixes)
