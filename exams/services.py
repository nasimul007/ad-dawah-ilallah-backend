"""
Exam domain logic: access checks, attempt lifecycle, auto-grading, scoring,
result visibility and analytics. Views stay thin and call into here.
"""
import random
import re
import secrets
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from accounts.scoping import is_platform_admin

from .models import Exam, ExamAnswer, ExamAttempt, ExamSection, Question, QuestionOption

# Autosaves arriving this long after the deadline are still accepted (network lag).
AUTOSAVE_GRACE = timedelta(seconds=30)
# Enrollment statuses that may take an exam / see exams.
ACTIVE_ENROLLMENT = ("active",)
VISIBLE_ENROLLMENT = ("active", "completed")

SINGLE_CHOICE_TYPES = {Question.MCQ, Question.DROPDOWN, Question.TRUE_FALSE}
CHOICE_TYPES = SINGLE_CHOICE_TYPES | {Question.CHECKBOX}
MANUAL_TYPES = {Question.PARAGRAPH, Question.FILE}

ZERO = Decimal("0")
TWO_PLACES = Decimal("0.01")


def q2(value):
    return Decimal(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# Access
# ---------------------------------------------------------------------------

AUTHOR_PERMISSION = "EXAM_MANAGE"
GRADE_PERMISSION = "EXAMS_GRADE"
# Holders of this code manage the whole institution (not only offerings they teach).
INSTITUTION_WIDE_PERMISSION = "USER_MANAGEMENT"


def staff_exam_queryset(user):
    """Exams a staff member may read (authors and graders)."""
    qs = Exam.objects.select_related("course_offering__course", "course_offering__academic_term")
    if is_platform_admin(user):
        return qs
    if not (user.has_permission_code(AUTHOR_PERMISSION) or user.has_permission_code(GRADE_PERMISSION)):
        return qs.none()
    if not user.institution_id:
        return qs.none()
    return qs.filter(institution_id=user.institution_id)


def _teaches(user, offering_id):
    from academics.models import CourseInstructor
    return CourseInstructor.objects.filter(course_offering_id=offering_id, user=user).exists()


def can_work_on_offering(user, offering, permission):
    """Author/grade rights on an offering: platform admin, institution-wide
    manager in the same institution, or an instructor of that offering."""
    if is_platform_admin(user):
        return True
    if offering is None or offering.institution_id != user.institution_id:
        return False
    if not user.has_permission_code(permission):
        return False
    if user.has_permission_code(INSTITUTION_WIDE_PERMISSION):
        return True
    return _teaches(user, offering.pk)


def can_author(user, exam):
    return can_work_on_offering(user, exam.course_offering, AUTHOR_PERMISSION)


def can_grade(user, exam):
    return can_work_on_offering(user, exam.course_offering, GRADE_PERMISSION) or can_author(user, exam)


def student_enrollment(user, exam, statuses=ACTIVE_ENROLLMENT):
    from academics.models import CourseEnrollment
    return CourseEnrollment.objects.filter(
        course_offering_id=exam.course_offering_id, student=user, status__in=statuses
    ).first()


def student_exam_queryset(user):
    """Published/closed exams of offerings the student is enrolled in."""
    return (
        Exam.objects.filter(
            status__in=[Exam.STATUS_PUBLISHED, Exam.STATUS_CLOSED],
            course_offering__enrollments__student=user,
            course_offering__enrollments__status__in=VISIBLE_ENROLLMENT,
        )
        .select_related("course_offering__course")
        .distinct()
    )


# ---------------------------------------------------------------------------
# Totals / question helpers
# ---------------------------------------------------------------------------

def is_gradable(question):
    """Scale questions are a survey item unless a correct value is configured."""
    if question.type == Question.SCALE:
        return (question.config or {}).get("correct_value") not in (None, "")
    return True


def question_max(question):
    return question.marks if is_gradable(question) else ZERO


def recompute_total(exam):
    questions = list(exam.questions.all())
    maxes = [question_max(q) for q in questions]
    total = sum(maxes, ZERO)
    n = exam.questions_per_attempt
    if n and 0 < n < len(maxes):
        total = q2(total / len(maxes) * n)
    exam.total_marks = q2(total)
    exam.save(update_fields=["total_marks", "updated_at"])
    return exam.total_marks


def ensure_true_false_options(question):
    if question.type == Question.TRUE_FALSE and not question.options.exists():
        QuestionOption.objects.bulk_create([
            QuestionOption(question=question, text="True", order=0),
            QuestionOption(question=question, text="False", order=1),
        ])


def copy_question(source, *, exam=None, bank=None, section=None, order=None):
    clone = Question.objects.create(
        exam=exam, bank=bank, section=section,
        type=source.type, prompt=source.prompt, help_text=source.help_text,
        required=source.required, marks=source.marks, partial_credit=source.partial_credit,
        negative_marks=source.negative_marks, config=dict(source.config or {}),
        explanation=source.explanation, order=source.order if order is None else order,
    )
    QuestionOption.objects.bulk_create([
        QuestionOption(question=clone, text=o.text, is_correct=o.is_correct, order=o.order)
        for o in source.options.all()
    ])
    return clone


def next_question_order(exam=None, bank=None):
    qs = Question.objects.filter(exam=exam) if exam is not None else Question.objects.filter(bank=bank)
    last = qs.order_by("-order").values_list("order", flat=True).first()
    return 0 if last is None else last + 1


@transaction.atomic
def duplicate_exam(exam, user):
    clone = Exam.objects.create(
        institution=exam.institution, course_offering=exam.course_offering,
        title=f"{exam.title} (copy)"[:200], description=exam.description,
        instructions=exam.instructions, status=Exam.STATUS_DRAFT,
        opens_at=exam.opens_at, closes_at=exam.closes_at,
        duration_minutes=exam.duration_minutes, max_attempts=exam.max_attempts,
        shuffle_questions=exam.shuffle_questions, shuffle_options=exam.shuffle_options,
        questions_per_attempt=exam.questions_per_attempt, pass_marks=exam.pass_marks,
        weight_percent=exam.weight_percent, results_visibility=exam.results_visibility,
        show_correct_answers=exam.show_correct_answers, created_by=user,
    )
    section_map = {}
    for s in exam.sections.all():
        section_map[s.pk] = ExamSection.objects.create(
            exam=clone, title=s.title, description=s.description, order=s.order
        )
    for q in exam.questions.prefetch_related("options"):
        copy_question(q, exam=clone, section=section_map.get(q.section_id))
    recompute_total(clone)
    return clone


def new_share_token():
    return secrets.token_urlsafe(16)[:22]


# ---------------------------------------------------------------------------
# Window / state
# ---------------------------------------------------------------------------

def window_open(exam, now=None):
    now = now or timezone.now()
    if exam.status != Exam.STATUS_PUBLISHED:
        return False
    if exam.opens_at and now < exam.opens_at:
        return False
    if exam.closes_at and now >= exam.closes_at:
        return False
    return True


def window_ended(exam, now=None):
    now = now or timezone.now()
    return exam.status == Exam.STATUS_CLOSED or bool(exam.closes_at and now >= exam.closes_at)


def results_visible(exam, now=None):
    """Whether graded scores may be shown to students (per exam settings)."""
    now = now or timezone.now()
    if exam.results_published:
        return True
    if exam.results_visibility == Exam.RESULTS_IMMEDIATE:
        return True
    if exam.results_visibility == Exam.RESULTS_AFTER_CLOSE:
        return window_ended(exam, now)
    return False


def attempt_result_visible(attempt, now=None):
    return attempt.status == ExamAttempt.STATUS_GRADED and results_visible(attempt.exam, now)


def student_state(exam, attempts, now=None):
    """
    Computed state for one student:
    in_progress / open / upcoming / graded / submitted / missed / closed.
    `attempts` is the student's attempts for this exam (any order).
    """
    now = now or timezone.now()
    used = len(attempts)
    if any(a.status == ExamAttempt.STATUS_IN_PROGRESS for a in attempts):
        return "in_progress"
    attempts_left = max(exam.max_attempts - used, 0)
    if exam.status == Exam.STATUS_PUBLISHED and attempts_left > 0 and not window_ended(exam, now):
        if exam.opens_at and now < exam.opens_at:
            return "upcoming"
        return "open"
    if used:
        latest = max(attempts, key=lambda a: a.attempt_number)
        if attempt_result_visible(latest, now):
            return "graded"
        return "submitted"
    if exam.closes_at and now >= exam.closes_at:
        return "missed"
    return "closed"


# ---------------------------------------------------------------------------
# Attempt lifecycle
# ---------------------------------------------------------------------------

class ExamError(Exception):
    def __init__(self, message, code="invalid"):
        super().__init__(message)
        self.message = message
        self.code = code


def _build_layout(exam):
    questions = list(exam.questions.select_related("section").prefetch_related("options"))
    section_order = {s.pk: (s.order, s.pk) for s in exam.sections.all()}

    def key(q):
        return (section_order.get(q.section_id, (-1, 0)), q.order, q.pk)

    questions.sort(key=key)
    n = exam.questions_per_attempt
    if n and n < len(questions):
        drawn = set(q.pk for q in random.sample(questions, n))
        questions = [q for q in questions if q.pk in drawn]
    if exam.shuffle_questions:
        # Shuffle within each section so section headers stay meaningful.
        groups = {}
        for q in questions:
            groups.setdefault(q.section_id, []).append(q)
        ordered = []
        for sid in sorted(groups, key=lambda s: section_order.get(s, (-1, 0))):
            group = groups[sid]
            random.shuffle(group)
            ordered.extend(group)
        questions = ordered
    options = {}
    for q in questions:
        ids = [o.pk for o in q.options.all()]
        if exam.shuffle_options and q.type in CHOICE_TYPES and q.type != Question.TRUE_FALSE:
            random.shuffle(ids)
        if ids:
            options[str(q.pk)] = ids
    max_score = sum((question_max(q) for q in questions), ZERO)
    return {"questions": [q.pk for q in questions], "options": options}, q2(max_score)


def start_attempt(exam, user, now=None):
    """Start (or resume) an attempt. Raises ExamError when not allowed."""
    now = now or timezone.now()
    enrollment = student_enrollment(user, exam)
    if enrollment is None:
        raise ExamError("You are not actively enrolled in this course.", "not_enrolled")
    with transaction.atomic():
        # Lock the exam row so two tabs can't create two attempts at once.
        exam = Exam.objects.select_for_update().get(pk=exam.pk)
        attempts = list(ExamAttempt.objects.filter(exam=exam, student=user))
        expire_attempts([a for a in attempts if a.status == ExamAttempt.STATUS_IN_PROGRESS], now)
        current = next((a for a in attempts if a.status == ExamAttempt.STATUS_IN_PROGRESS), None)
        if current is not None:
            return current, False
        if not window_open(exam, now):
            if exam.opens_at and now < exam.opens_at and exam.status == Exam.STATUS_PUBLISHED:
                raise ExamError("This exam has not opened yet.", "not_open")
            raise ExamError("This exam is closed.", "closed")
        if len(attempts) >= exam.max_attempts:
            raise ExamError("You have no attempts left.", "no_attempts")
        layout, max_score = _build_layout(exam)
        if not layout["questions"]:
            raise ExamError("This exam has no questions.", "empty")
        deadline = None
        if exam.duration_minutes:
            deadline = now + timedelta(minutes=exam.duration_minutes)
        if exam.closes_at:
            deadline = min(deadline, exam.closes_at) if deadline else exam.closes_at
        attempt = ExamAttempt.objects.create(
            exam=exam, student=user, enrollment=enrollment,
            attempt_number=max([a.attempt_number for a in attempts], default=0) + 1,
            status=ExamAttempt.STATUS_IN_PROGRESS, layout=layout, max_score=max_score,
            deadline_at=deadline,
        )
        return attempt, True


def is_expired(attempt, now=None, grace=AUTOSAVE_GRACE):
    now = now or timezone.now()
    return bool(attempt.deadline_at and now > attempt.deadline_at + grace)


def expire_attempts(attempts, now=None):
    """Lazily auto-submit in-progress attempts whose deadline (plus grace) passed."""
    now = now or timezone.now()
    count = 0
    for attempt in attempts:
        if attempt.status == ExamAttempt.STATUS_IN_PROGRESS and is_expired(attempt, now):
            submit_attempt(attempt, auto=True, now=now)
            count += 1
    return count


def expire_overdue(queryset=None, now=None):
    now = now or timezone.now()
    qs = queryset if queryset is not None else ExamAttempt.objects.all()
    overdue = qs.filter(
        status=ExamAttempt.STATUS_IN_PROGRESS, deadline_at__lt=now - AUTOSAVE_GRACE
    ).select_related("exam")
    return expire_attempts(list(overdue), now)


def _normalize(text, case_sensitive):
    text = re.sub(r"\s+", " ", (text or "").strip())
    return text if case_sensitive else text.casefold()


def grade_answer(answer, question):
    """Set marks_awarded / is_correct / needs_review for one answer (auto)."""
    if answer.manually_graded:
        return
    config = question.config or {}
    marks = question.marks
    negative = question.negative_marks or ZERO
    answer.needs_review = False

    if question.type in CHOICE_TYPES:
        selected = set(answer.selected_options.values_list("pk", flat=True))
        correct = set(o.pk for o in question.options.all() if o.is_correct)
        if not selected:
            answer.marks_awarded, answer.is_correct = ZERO, False
            return
        if not correct:
            # No key set: nothing to grade against.
            answer.marks_awarded, answer.is_correct = ZERO, None
            return
        if selected == correct:
            answer.marks_awarded, answer.is_correct = marks, True
            return
        if question.type == Question.CHECKBOX and question.partial_credit:
            right = len(selected & correct)
            wrong = len(selected - correct)
            fraction = max(Decimal(right - wrong), ZERO) / Decimal(len(correct))
            answer.marks_awarded, answer.is_correct = q2(marks * fraction), False
            return
        answer.marks_awarded, answer.is_correct = -negative, False
        return

    if question.type == Question.SHORT:
        accepted = [a for a in (config.get("accepted_answers") or []) if str(a).strip()]
        if not answer.text_answer.strip():
            answer.marks_awarded, answer.is_correct = ZERO, False
            return
        if not accepted:
            answer.marks_awarded, answer.is_correct, answer.needs_review = None, None, True
            return
        cs = bool(config.get("case_sensitive"))
        given = _normalize(answer.text_answer, cs)
        if any(_normalize(str(a), cs) == given for a in accepted):
            answer.marks_awarded, answer.is_correct = marks, True
        else:
            answer.marks_awarded, answer.is_correct = -negative, False
        return

    if question.type == Question.SCALE:
        target = config.get("correct_value")
        if target in (None, ""):
            answer.marks_awarded, answer.is_correct = ZERO, None
            return
        try:
            ok = answer.scale_value is not None and int(answer.scale_value) == int(target)
        except (TypeError, ValueError):
            ok = False
        answer.marks_awarded, answer.is_correct = (marks if ok else ZERO), ok
        return

    # Paragraph / file: manual review when answered.
    has_answer = bool(answer.text_answer.strip()) or bool(answer.attachment_ids)
    if not has_answer:
        answer.marks_awarded, answer.is_correct = ZERO, False
        return
    answer.marks_awarded, answer.is_correct, answer.needs_review = None, None, True


def recompute_attempt_score(attempt, save=True):
    answers = list(attempt.answers.all())
    auto = sum((a.marks_awarded or ZERO for a in answers if not a.manually_graded), ZERO)
    manual = sum((a.marks_awarded or ZERO for a in answers if a.manually_graded), ZERO)
    attempt.auto_score = q2(auto)
    attempt.manual_score = q2(manual)
    attempt.needs_review = any(a.needs_review for a in answers)
    if attempt.status != ExamAttempt.STATUS_IN_PROGRESS:
        if attempt.needs_review:
            attempt.status = ExamAttempt.STATUS_SUBMITTED
            attempt.score = None
        else:
            attempt.status = ExamAttempt.STATUS_GRADED
            attempt.score = q2(max(auto + manual, ZERO))
    if save:
        attempt.save(update_fields=[
            "auto_score", "manual_score", "needs_review", "status", "score",
        ])
    return attempt


def submit_attempt(attempt, auto=False, now=None):
    """Finalize an in-progress attempt and auto-grade it."""
    now = now or timezone.now()
    with transaction.atomic():
        attempt = ExamAttempt.objects.select_for_update().select_related("exam").get(pk=attempt.pk)
        if attempt.status != ExamAttempt.STATUS_IN_PROGRESS:
            return attempt
        qids = list((attempt.layout or {}).get("questions") or [])
        questions = {
            q.pk: q for q in Question.objects.filter(pk__in=qids).prefetch_related("options")
        }
        existing = {a.question_id: a for a in attempt.answers.prefetch_related("selected_options")}
        for qid in qids:
            q = questions.get(qid)
            if q is None:
                continue  # question deleted mid-attempt
            answer = existing.get(qid) or ExamAnswer.objects.create(attempt=attempt, question=q)
            grade_answer(answer, q)
            answer.save(update_fields=["marks_awarded", "is_correct", "needs_review", "saved_at"])
        attempt.status = ExamAttempt.STATUS_SUBMITTED
        attempt.submitted_at = now
        if attempt.deadline_at and now > attempt.deadline_at:
            attempt.submitted_at = attempt.deadline_at
        attempt.auto_submitted = auto
        attempt.save(update_fields=["status", "submitted_at", "auto_submitted"])
        recompute_attempt_score(attempt)
        if attempt.status == ExamAttempt.STATUS_GRADED:
            attempt.graded_at = now
            attempt.save(update_fields=["graded_at"])
    return attempt


def regrade_question(question):
    """Re-run auto grading on submitted answers after the key changed."""
    answers = ExamAnswer.objects.filter(
        question=question, manually_graded=False,
    ).exclude(attempt__status=ExamAttempt.STATUS_IN_PROGRESS).select_related("attempt")
    touched = set()
    for answer in answers:
        grade_answer(answer, question)
        answer.save(update_fields=["marks_awarded", "is_correct", "needs_review"])
        touched.add(answer.attempt)
    for attempt in touched:
        recompute_attempt_score(attempt)


# ---------------------------------------------------------------------------
# Analytics
# ---------------------------------------------------------------------------

def attempt_counts(exam_ids):
    rows = (
        ExamAttempt.objects.filter(exam_id__in=exam_ids)
        .values("exam_id")
        .annotate(
            in_progress=Count("id", filter=Q(status=ExamAttempt.STATUS_IN_PROGRESS)),
            submitted=Count("id", filter=Q(status=ExamAttempt.STATUS_SUBMITTED)),
            graded=Count("id", filter=Q(status=ExamAttempt.STATUS_GRADED)),
            needs_review=Count("id", filter=Q(needs_review=True)),
        )
    )
    out = {r["exam_id"]: r for r in rows}
    empty = {"in_progress": 0, "submitted": 0, "graded": 0, "needs_review": 0}
    return {eid: {k: out.get(eid, empty)[k] for k in empty} for eid in exam_ids}


def exam_analytics(exam):
    from academics.models import CourseEnrollment

    done = ExamAttempt.objects.filter(
        exam=exam, status__in=[ExamAttempt.STATUS_SUBMITTED, ExamAttempt.STATUS_GRADED]
    )
    counts = attempt_counts([exam.pk])[exam.pk]
    enrolled = CourseEnrollment.objects.filter(
        course_offering_id=exam.course_offering_id, status__in=ACTIVE_ENROLLMENT
    ).count()
    started = ExamAttempt.objects.filter(exam=exam).values("student").distinct().count()

    graded = list(done.filter(status=ExamAttempt.STATUS_GRADED).values_list("score", "max_score"))
    percents = [float(s) / float(m) * 100 for s, m in graded if s is not None and m]
    scores = [float(s) for s, _ in graded if s is not None]
    passed = None
    if exam.pass_marks is not None and scores:
        passed = sum(1 for s in scores if s >= float(exam.pass_marks))
    buckets = [0] * 10
    for p in percents:
        buckets[min(int(p // 10), 9)] += 1

    questions = []
    answers = ExamAnswer.objects.filter(attempt__in=done)
    per_q = {
        r["question_id"]: r
        for r in answers.values("question_id").annotate(
            total=Count("id", distinct=True),
            correct=Count("id", filter=Q(is_correct=True), distinct=True),
            review=Count("id", filter=Q(needs_review=True), distinct=True),
        )
    }
    option_counts = {
        r["selected_options"]: r["n"]
        for r in answers.filter(selected_options__isnull=False)
        .values("selected_options").annotate(n=Count("id"))
    }
    marks_by_q = {}
    for qid, marks in answers.filter(marks_awarded__isnull=False).values_list("question_id", "marks_awarded"):
        marks_by_q.setdefault(qid, []).append(float(marks))
    scale_counts = {}
    for qid, val in answers.filter(scale_value__isnull=False).values_list("question_id", "scale_value"):
        scale_counts.setdefault(qid, {}).setdefault(val, 0)
        scale_counts[qid][val] += 1

    for q in exam.questions.prefetch_related("options").select_related("section"):
        row = per_q.get(q.pk, {})
        total = row.get("total", 0)
        marks_list = marks_by_q.get(q.pk, [])
        questions.append({
            "id": q.pk,
            "prompt": q.prompt,
            "type": q.type,
            "marks": float(q.marks),
            "responses": total,
            "correct": row.get("correct", 0),
            "correct_pct": round(row.get("correct", 0) / total * 100, 1) if total else None,
            "needs_review": row.get("review", 0),
            "avg_marks": round(sum(marks_list) / len(marks_list), 2) if marks_list else None,
            "options": [
                {"id": o.pk, "text": o.text, "is_correct": o.is_correct, "count": option_counts.get(o.pk, 0)}
                for o in q.options.all()
            ],
            "scale": [
                {"value": k, "count": v} for k, v in sorted(scale_counts.get(q.pk, {}).items())
            ],
        })

    return {
        "counts": {**counts, "enrolled": enrolled, "not_started": max(enrolled - started, 0)},
        "score": {
            "graded": len(scores),
            "average": round(sum(scores) / len(scores), 2) if scores else None,
            "average_percent": round(sum(percents) / len(percents), 1) if percents else None,
            "highest": max(scores) if scores else None,
            "lowest": min(scores) if scores else None,
            "passed": passed,
            "pass_rate": round(passed / len(scores) * 100, 1) if passed is not None else None,
            "distribution": [
                {"range": f"{i * 10}-{i * 10 + 10}", "count": c} for i, c in enumerate(buckets)
            ],
        },
        "questions": questions,
    }
