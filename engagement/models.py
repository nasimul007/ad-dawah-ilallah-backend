"""
Engagement: in-app notifications (+ email), announcements, lesson Q&A,
reviews & ratings.

CONTRACT: other apps create notifications only through
`engagement.services.notify(...)`. The Notification fields below are stable.
"""
from django.conf import settings
from django.db import models


class Notification(models.Model):
    # kind values used across apps (free-form, but keep to this list):
    # exam_published, exam_graded, assignment_published, assignment_graded,
    # assignment_due, enrollment_approved, enrollment_rejected, payment_recorded,
    # announcement, qa_reply, result_published, certificate_issued, system
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    kind = models.CharField(max_length=40, default="system")
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True, default="")
    link = models.CharField(max_length=500, blank=True, default="")  # app path, e.g. "/exams/12"
    data = models.JSONField(default=dict, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    emailed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["recipient", "read_at"])]

    def __str__(self):
        return f"{self.recipient_id}: {self.title}"


# ---------------------------------------------------------------------------
# Notification preferences
# ---------------------------------------------------------------------------

# Email preferences are stored per *group* of kinds. In-app is always on.
KIND_GROUPS = {
    "assessments": {
        "exam_published", "exam_graded", "assignment_published", "assignment_graded",
        "result_published",
    },
    "reminders": {"assignment_due", "exam_due"},
    "enrollment": {"enrollment_approved", "enrollment_rejected", "payment_recorded", "certificate_issued"},
    "announcements": {"announcement"},
    "community": {"qa_reply"},
    "system": {"system"},
}
EMAIL_GROUPS = tuple(KIND_GROUPS)


def kind_group(kind):
    for group, kinds in KIND_GROUPS.items():
        if kind in kinds:
            return group
    return "system"


class NotificationPreference(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notification_preference"
    )
    email_enabled = models.BooleanField(default=True)  # master switch
    # {"assessments": true, "reminders": false, ...}; missing group = enabled
    email_groups = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def allows_email(self, kind):
        if not self.email_enabled:
            return False
        return bool(self.email_groups.get(kind_group(kind), True))

    def __str__(self):
        return f"prefs({self.user_id})"


# ---------------------------------------------------------------------------
# Announcements
# ---------------------------------------------------------------------------

class Announcement(models.Model):
    institution = models.ForeignKey(
        "institutions.Institution", on_delete=models.CASCADE, related_name="announcements"
    )
    # null = institution-wide
    course_offering = models.ForeignKey(
        "academics.CourseOffering", on_delete=models.CASCADE, null=True, blank=True,
        related_name="announcements",
    )
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True, default="")
    pinned = models.BooleanField(default=False)
    publish_at = models.DateTimeField()
    send_email = models.BooleanField(default=False)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="announcements_authored",
    )
    notified_at = models.DateTimeField(null=True, blank=True)  # recipients notified
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-pinned", "-publish_at"]
        indexes = [models.Index(fields=["institution", "publish_at"])]

    def __str__(self):
        return self.title


class AnnouncementRead(models.Model):
    announcement = models.ForeignKey(Announcement, on_delete=models.CASCADE, related_name="reads")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    seen_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("announcement", "user")


# ---------------------------------------------------------------------------
# Lesson Q&A (on courses.CourseContent)
# ---------------------------------------------------------------------------

class LessonQuestion(models.Model):
    content = models.ForeignKey("courses.CourseContent", on_delete=models.CASCADE, related_name="questions")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lesson_questions"
    )
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True, default="")
    accepted_answer = models.ForeignKey(
        "LessonAnswer", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    is_hidden = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class LessonAnswer(models.Model):
    question = models.ForeignKey(LessonQuestion, on_delete=models.CASCADE, related_name="answers")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lesson_answers"
    )
    body = models.TextField()
    # Snapshot at creation: author was staff/instructor for this course.
    author_is_staff = models.BooleanField(default=False)
    is_hidden = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]


class QuestionVote(models.Model):
    question = models.ForeignKey(LessonQuestion, on_delete=models.CASCADE, related_name="votes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")

    class Meta:
        unique_together = ("question", "user")


class AnswerVote(models.Model):
    answer = models.ForeignKey(LessonAnswer, on_delete=models.CASCADE, related_name="votes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")

    class Meta:
        unique_together = ("answer", "user")


# ---------------------------------------------------------------------------
# Course reviews (on academics.Course)
# ---------------------------------------------------------------------------

class CourseReview(models.Model):
    course = models.ForeignKey("academics.Course", on_delete=models.CASCADE, related_name="reviews")
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="course_reviews"
    )
    rating = models.PositiveSmallIntegerField()
    text = models.TextField(blank=True, default="")
    is_hidden = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        unique_together = ("course", "student")


# ---------------------------------------------------------------------------
# Due-date reminder log (idempotency)
# ---------------------------------------------------------------------------

class DueReminder(models.Model):
    KIND_ASSIGNMENT = "assignment_due"
    KIND_EXAM = "exam_due"
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=40)
    object_id = models.PositiveBigIntegerField()
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "kind", "object_id")
