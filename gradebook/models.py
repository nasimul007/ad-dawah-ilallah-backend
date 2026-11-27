"""
Gradebook: computed results (no copies of marks are stored here).

Marks live in their source apps (academics assignments / assessments,
exams attempts). This app only stores user preferences and workflow state
that the source models don't have.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone


class LeaderboardPreference(models.Model):
    """A learner's choice about appearing by name on leaderboards."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="leaderboard_preference"
    )
    # False -> other students see "Anonymous learner" (staff always see names).
    show_name = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user_id}: {'named' if self.show_name else 'anonymous'}"


class RevisionRequest(models.Model):
    """
    "Return for revision" on an assignment submission. While open, the
    submission is ungraded and the student may replace their answer once
    via the gradebook resubmit endpoint.
    """

    submission = models.OneToOneField(
        "academics.AssignmentSubmission", on_delete=models.CASCADE, related_name="revision_request"
    )
    note = models.TextField(blank=True, default="")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    requested_at = models.DateTimeField(default=timezone.now)
    resubmitted_at = models.DateTimeField(null=True, blank=True)

    @property
    def is_open(self):
        return self.resubmitted_at is None

    def __str__(self):
        return f"revision for submission {self.submission_id}"
