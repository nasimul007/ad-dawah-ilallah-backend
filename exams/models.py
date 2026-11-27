"""
Online exams (Google-Forms-style builder + timed taking + grading).

CONTRACT: the gradebook, leaderboard and instructor-portal code read
`Exam` and `ExamAttempt` by the field names below. Fields may be added,
but do not rename or remove the ones marked (contract).
"""
from decimal import Decimal

from django.conf import settings
from django.db import models


class Exam(models.Model):
    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = (
        (STATUS_DRAFT, "Draft"),
        (STATUS_PUBLISHED, "Published"),
        (STATUS_CLOSED, "Closed"),
    )

    RESULTS_IMMEDIATE = "immediate"   # score shown right after submit (if fully auto-graded)
    RESULTS_AFTER_CLOSE = "after_close"  # once closes_at has passed
    RESULTS_MANUAL = "manual"         # when results_published is set
    RESULTS_CHOICES = (
        (RESULTS_IMMEDIATE, "Immediately"),
        (RESULTS_AFTER_CLOSE, "After the exam closes"),
        (RESULTS_MANUAL, "When released by the instructor"),
    )

    institution = models.ForeignKey(  # (contract)
        "institutions.Institution", on_delete=models.CASCADE, related_name="exams"
    )
    course_offering = models.ForeignKey(  # (contract)
        "academics.CourseOffering", on_delete=models.CASCADE, related_name="exams"
    )
    title = models.CharField(max_length=200)  # (contract)
    description = models.TextField(blank=True, default="")
    instructions = models.TextField(blank=True, default="")

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT)  # (contract)
    opens_at = models.DateTimeField(null=True, blank=True)  # (contract) null = open once published
    closes_at = models.DateTimeField(null=True, blank=True)  # (contract) null = no close
    duration_minutes = models.PositiveIntegerField(null=True, blank=True)  # (contract) null = untimed
    max_attempts = models.PositiveIntegerField(default=1)

    shuffle_questions = models.BooleanField(default=False)
    shuffle_options = models.BooleanField(default=False)
    # Random draw: when set, each attempt gets this many questions from the pool.
    questions_per_attempt = models.PositiveIntegerField(null=True, blank=True)

    total_marks = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal("0"))  # (contract)
    pass_marks = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    # Weight in the course gradebook (percent). Null = not weighted.
    weight_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)

    results_visibility = models.CharField(
        max_length=20, choices=RESULTS_CHOICES, default=RESULTS_AFTER_CLOSE
    )
    results_published = models.BooleanField(default=False)  # (contract)
    show_correct_answers = models.BooleanField(default=False)

    # Shareable link token (still requires an enrolled, logged-in student).
    share_token = models.CharField(max_length=32, unique=True, null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="exams_created",
    )

    class Meta:
        ordering = ["-opens_at", "-created_at"]
        indexes = [models.Index(fields=["course_offering", "status"])]

    def __str__(self):
        return self.title


class QuestionBank(models.Model):
    """Reusable pool of questions for an institution (optionally tied to a course)."""

    institution = models.ForeignKey(
        "institutions.Institution", on_delete=models.CASCADE, related_name="question_banks"
    )
    course = models.ForeignKey(
        "academics.Course", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="question_banks",
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="question_banks_created",
    )

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class ExamSection(models.Model):
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="sections")
    title = models.CharField(max_length=200, blank=True, default="")
    description = models.TextField(blank=True, default="")
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]


class Question(models.Model):
    """A question lives either in an exam (optionally in a section) or in a bank."""

    MCQ = "mcq"              # single choice (radio)
    CHECKBOX = "checkbox"    # multiple choice
    DROPDOWN = "dropdown"    # single choice (select)
    TRUE_FALSE = "true_false"
    SHORT = "short"          # one line; auto-graded against accepted_answers if given
    PARAGRAPH = "paragraph"  # manual grading
    SCALE = "scale"          # linear scale; ungraded unless correct value set in config
    FILE = "file"            # file upload; manual grading
    TYPE_CHOICES = (
        (MCQ, "Multiple choice"),
        (CHECKBOX, "Checkboxes"),
        (DROPDOWN, "Dropdown"),
        (TRUE_FALSE, "True / false"),
        (SHORT, "Short answer"),
        (PARAGRAPH, "Paragraph"),
        (SCALE, "Linear scale"),
        (FILE, "File upload"),
    )
    AUTO_GRADED_TYPES = {MCQ, CHECKBOX, DROPDOWN, TRUE_FALSE}

    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, null=True, blank=True, related_name="questions")
    section = models.ForeignKey(ExamSection, on_delete=models.SET_NULL, null=True, blank=True, related_name="questions")
    bank = models.ForeignKey(QuestionBank, on_delete=models.CASCADE, null=True, blank=True, related_name="questions")

    type = models.CharField(max_length=20, choices=TYPE_CHOICES, default=MCQ)
    prompt = models.TextField()
    help_text = models.TextField(blank=True, default="")
    required = models.BooleanField(default=True)
    marks = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("1"))
    # CHECKBOX: award marks proportionally instead of all-or-nothing.
    partial_credit = models.BooleanField(default=False)
    negative_marks = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0"))
    # Type-specific settings, e.g. SHORT: {"accepted_answers": [...], "case_sensitive": false}
    # SCALE: {"min": 1, "max": 5, "min_label": "", "max_label": ""}
    # FILE: {"max_files": 1, "allowed_types": ["pdf", "image"]}
    config = models.JSONField(default=dict, blank=True)
    explanation = models.TextField(blank=True, default="")  # shown after results release
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.prompt[:60]


class QuestionOption(models.Model):
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="options")
    text = models.CharField(max_length=500)
    is_correct = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]


class ExamAttempt(models.Model):
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_SUBMITTED = "submitted"   # awaiting manual review of some answers
    STATUS_GRADED = "graded"         # final score known
    STATUS_CHOICES = (
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_GRADED, "Graded"),
    )

    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="attempts")  # (contract)
    student = models.ForeignKey(  # (contract)
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="exam_attempts"
    )
    enrollment = models.ForeignKey(
        "academics.CourseEnrollment", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="exam_attempts",
    )
    attempt_number = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_IN_PROGRESS)  # (contract)

    started_at = models.DateTimeField(auto_now_add=True)  # (contract)
    deadline_at = models.DateTimeField(null=True, blank=True)  # (contract) server-enforced end time
    submitted_at = models.DateTimeField(null=True, blank=True)  # (contract)
    auto_submitted = models.BooleanField(default=False)  # submitted by the timer

    # Question ids (and option order) frozen for this attempt: {"questions": [ids], "options": {qid: [ids]}}
    layout = models.JSONField(default=dict, blank=True)

    auto_score = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal("0"))
    manual_score = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal("0"))
    score = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)  # (contract) final
    max_score = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal("0"))  # (contract)
    needs_review = models.BooleanField(default=False)  # (contract) has ungraded manual answers

    feedback = models.TextField(blank=True, default="")
    graded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="exam_attempts_graded",
    )
    graded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["exam", "student", "attempt_number"], name="uniq_exam_attempt_number"
            )
        ]
        indexes = [models.Index(fields=["exam", "status"]), models.Index(fields=["student", "status"])]

    @property
    def percent(self):
        if self.score is None or not self.max_score:
            return None
        return float(self.score) / float(self.max_score) * 100


class ExamAnswer(models.Model):
    attempt = models.ForeignKey(ExamAttempt, on_delete=models.CASCADE, related_name="answers")
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="answers")
    selected_options = models.ManyToManyField(QuestionOption, blank=True, related_name="answers")
    text_answer = models.TextField(blank=True, default="")
    scale_value = models.IntegerField(null=True, blank=True)
    # FILE questions: list of files.FileUpload ids (entity_type "exam_answer").
    attachment_ids = models.JSONField(default=list, blank=True)

    marks_awarded = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    is_correct = models.BooleanField(null=True, blank=True)
    needs_review = models.BooleanField(default=False)
    # True once a grader set marks by hand (overrides the auto score).
    manually_graded = models.BooleanField(default=False)
    # Student's "flag for review" marker in the taking UI.
    flagged = models.BooleanField(default=False)
    feedback = models.TextField(blank=True, default="")
    saved_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["attempt", "question"], name="uniq_exam_answer")
        ]
