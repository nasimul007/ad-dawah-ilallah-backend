"""
Learner-side state for course content: per-lesson progress, notes,
bookmarks, a daily activity roll-up (streaks / time learned) and
certificates of completion.

Contract relied on by other apps: `LessonProgress(user, content,
completed_at, progress_percent)`.
"""
import secrets

from django.conf import settings
from django.core.validators import MaxValueValidator
from django.db import models

# Unambiguous alphabet for human-typed verification codes (no 0/O, 1/I/L).
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 10


def generate_certificate_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


class LessonProgress(models.Model):
    STATUS_NOT_STARTED = "not_started"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_COMPLETED = "completed"
    STATUS_CHOICES = (
        (STATUS_NOT_STARTED, "Not started"),
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_COMPLETED, "Completed"),
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lesson_progress"
    )
    content = models.ForeignKey(
        "courses.CourseContent", on_delete=models.CASCADE, related_name="progress_records"
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_NOT_STARTED)
    progress_percent = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(100)])
    last_position_seconds = models.PositiveIntegerField(default=0)
    duration_seconds = models.PositiveIntegerField(
        null=True, blank=True, help_text="Media duration reported by the player, if known."
    )
    time_spent_seconds = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "learning_lesson_progress"
        constraints = [
            models.UniqueConstraint(fields=["user", "content"], name="uniq_lesson_progress_user_content"),
        ]
        indexes = [models.Index(fields=["user", "-updated_at"])]
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.user_id} · {self.content_id} · {self.progress_percent}%"


class LearningActivity(models.Model):
    """One row per user per day with learning activity (for streaks / time learned)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="learning_activity"
    )
    date = models.DateField()
    seconds = models.PositiveIntegerField(default=0)
    lessons_completed = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "learning_activity"
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="uniq_learning_activity_user_date")]
        ordering = ["-date"]


class LessonNote(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lesson_notes")
    content = models.ForeignKey("courses.CourseContent", on_delete=models.CASCADE, related_name="learner_notes")
    body = models.TextField(max_length=5000)
    video_seconds = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "learning_lesson_notes"
        ordering = ["video_seconds", "created_at"]
        indexes = [models.Index(fields=["user", "content"])]

    def __str__(self):
        return f"Note {self.pk} by {self.user_id}"


class Bookmark(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lesson_bookmarks")
    content = models.ForeignKey("courses.CourseContent", on_delete=models.CASCADE, related_name="bookmarks")
    label = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "learning_bookmarks"
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["user", "content"], name="uniq_bookmark_user_content")]


class Certificate(models.Model):
    """
    Certificate of completion for one enrollment. The display fields are a
    snapshot taken at issue time so later renames don't alter an issued
    certificate. Re-issuing a revoked certificate restores it and refreshes
    the snapshot but keeps the verification code.
    """

    enrollment = models.OneToOneField(
        "academics.CourseEnrollment", on_delete=models.CASCADE, related_name="certificate"
    )
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="certificates")
    institution = models.ForeignKey(
        "institutions.Institution", on_delete=models.CASCADE, related_name="certificates", null=True, blank=True
    )
    code = models.CharField(max_length=16, unique=True, default=generate_certificate_code, editable=False)

    student_name = models.CharField(max_length=255)
    course_title = models.CharField(max_length=255)
    course_code = models.CharField(max_length=50, blank=True, default="")
    institution_name = models.CharField(max_length=255, blank=True, default="")
    term_name = models.CharField(max_length=100, blank=True, default="")
    issue_date = models.DateField()
    grade = models.CharField(max_length=10, blank=True, default="")
    completion_percent = models.PositiveSmallIntegerField(default=0)

    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    is_revoked = models.BooleanField(default=False)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_reason = models.CharField(max_length=300, blank=True, default="")
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "learning_certificates"
        ordering = ["-issue_date", "-created_at"]

    def __str__(self):
        return f"{self.code} · {self.student_name} · {self.course_title}"
