"""Exams: authoring scope, taking/timer, auto-grading, manual grading, result visibility."""
import datetime
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.utils import timezone

from academics.models import AcademicTerm, Course, CourseEnrollment, CourseOffering
from analytics.models import AuditLog
from engagement.models import Notification
from exams.models import Exam, ExamAttempt, Question, QuestionBank
from tests.conftest import make_user, results

pytestmark = pytest.mark.django_db

BASE = "/api/exams"


@pytest.fixture
def exam(academic_setup, inst_a, instructor_a):
    return Exam.objects.create(
        institution=inst_a, course_offering=academic_setup["offering"], title="Quiz 1",
        created_by=instructor_a, results_visibility=Exam.RESULTS_IMMEDIATE,
    )


def add_q(client, exam, **data):
    payload = {"exam": exam.pk, "type": "mcq", "prompt": "Q", "marks": "1"}
    payload.update(data)
    res = client.post(f"{BASE}/questions/", payload, format="json")
    assert res.status_code == 201, res.content
    return res.json()


@pytest.fixture
def built_exam(api, exam, instructor_a):
    """mcq (2), checkbox partial (2), short auto (1), paragraph (3); published."""
    c = api(instructor_a)
    mcq = add_q(c, exam, prompt="2+2?", marks="2", options=[
        {"text": "3"}, {"text": "4", "is_correct": True}])
    cb = add_q(c, exam, type="checkbox", prompt="Primes", marks="2", partial_credit=True, options=[
        {"text": "2", "is_correct": True}, {"text": "3", "is_correct": True}, {"text": "4"}])
    short = add_q(c, exam, type="short", prompt="Capital of BD", marks="1",
                  config={"accepted_answers": ["Dhaka"]})
    para = add_q(c, exam, type="paragraph", prompt="Explain", marks="3")
    assert c.post(f"{BASE}/exams/{exam.pk}/publish/").status_code == 200
    exam.refresh_from_db()
    return {"exam": exam, "mcq": mcq, "cb": cb, "short": short, "para": para}


def start(api, user, exam):
    res = api(user).post(f"{BASE}/my-exams/{exam.pk}/start/")
    return res


# ── authoring & scope ───────────────────────────────────────────────────────

def test_instructor_builds_exam_and_total_is_recomputed(built_exam):
    exam = built_exam["exam"]
    assert exam.status == Exam.STATUS_PUBLISHED
    assert exam.total_marks == Decimal("8.00")
    assert Notification.objects.filter(kind="exam_published").count() == 2
    assert AuditLog.objects.filter(action="exam.publish").exists()


def test_true_false_gets_default_options(api, exam, instructor_a):
    q = add_q(api(instructor_a), exam, type="true_false", prompt="Sky is blue")
    assert [o["text"] for o in q["options"]] == ["True", "False"]


def test_single_choice_rejects_two_correct(api, exam, instructor_a):
    res = api(instructor_a).post(f"{BASE}/questions/", {
        "exam": exam.pk, "type": "mcq", "prompt": "x",
        "options": [{"text": "a", "is_correct": True}, {"text": "b", "is_correct": True}],
    }, format="json")
    assert res.status_code == 400


def test_cross_institution_denied(api, exam, admin_b):
    c = api(admin_b)
    assert c.get(f"{BASE}/exams/{exam.pk}/").status_code == 404
    assert results(c.get(f"{BASE}/exams/")) == []
    res = c.post(f"{BASE}/questions/", {"exam": exam.pk, "type": "mcq", "prompt": "x"}, format="json")
    assert res.status_code == 400


def test_admin_b_cannot_create_exam_on_foreign_offering(api, academic_setup, admin_b):
    res = api(admin_b).post(f"{BASE}/exams/", {
        "course_offering": academic_setup["offering"].pk, "title": "X"}, format="json")
    assert res.status_code == 400


def test_instructor_not_teaching_cannot_edit(api, exam, inst_a):
    other = make_user("teacher_b", "instructor", inst_a)
    c = api(other)
    assert c.get(f"{BASE}/exams/{exam.pk}/").status_code == 200  # institution read scope
    assert c.patch(f"{BASE}/exams/{exam.pk}/", {"title": "hack"}, format="json").status_code == 403
    assert c.post(f"{BASE}/exams/{exam.pk}/publish/").status_code == 403


def test_institution_admin_can_manage(api, exam, admin_a):
    assert api(admin_a).patch(f"{BASE}/exams/{exam.pk}/", {"title": "New"}, format="json").status_code == 200


def test_student_cannot_author(api, exam, student_a):
    assert api(student_a).get(f"{BASE}/exams/").status_code == 403
    assert api(student_a).post(f"{BASE}/questions/", {"exam": exam.pk, "prompt": "x"}).status_code == 403


def test_reorder_duplicate_and_bank_import(api, built_exam, instructor_a, inst_a):
    c = api(instructor_a)
    exam = built_exam["exam"]
    order = [built_exam["para"]["id"], built_exam["mcq"]["id"], built_exam["cb"]["id"], built_exam["short"]["id"]]
    assert c.post(f"{BASE}/exams/{exam.pk}/reorder/", {"questions": [{"id": i} for i in order]},
                  format="json").status_code == 200
    got = [q["id"] for q in c.get(f"{BASE}/exams/{exam.pk}/").json()["questions"]]
    assert got == order
    dup = c.post(f"{BASE}/questions/{built_exam['mcq']['id']}/duplicate/")
    assert dup.status_code == 201
    assert len(dup.json()["options"]) == 2
    bank = c.post(f"{BASE}/banks/", {"name": "Bank"}, format="json").json()
    add = c.post(f"{BASE}/questions/", {"bank": bank["id"], "type": "mcq", "prompt": "B1",
                                        "options": [{"text": "y", "is_correct": True}]}, format="json")
    assert add.status_code == 201
    imp = c.post(f"{BASE}/exams/{exam.pk}/import-questions/", {"bank": bank["id"]}, format="json")
    assert imp.status_code == 201
    assert Question.objects.filter(exam=exam, prompt="B1").count() == 1
    exam.refresh_from_db()
    assert exam.total_marks == Decimal("11.00")
    dup_exam = c.post(f"{BASE}/exams/{exam.pk}/duplicate/")
    assert dup_exam.status_code == 201
    assert Exam.objects.get(pk=dup_exam.json()["id"]).questions.count() == 6


def test_bank_cross_institution(api, admin_b, inst_a):
    bank = QuestionBank.objects.create(institution=inst_a, name="A bank")
    assert api(admin_b).get(f"{BASE}/banks/{bank.pk}/").status_code == 404


# ── student flow ────────────────────────────────────────────────────────────

def test_student_sees_only_published_enrolled_exams(api, exam, student_a, inst_a):
    assert api(student_a).get(f"{BASE}/my-exams/").json() == []  # draft
    exam.status = Exam.STATUS_PUBLISHED
    exam.save()
    rows = api(student_a).get(f"{BASE}/my-exams/").json()
    assert rows[0]["state"] == "open"
    outsider = make_user("student_out", "student", inst_a)
    assert api(outsider).get(f"{BASE}/my-exams/").json() == []
    assert api(outsider).post(f"{BASE}/my-exams/{exam.pk}/start/").status_code == 404


def test_attempt_hides_answer_key(api, built_exam, student_a):
    res = start(api, student_a, built_exam["exam"])
    assert res.status_code == 201
    data = api(student_a).get(f"{BASE}/my-attempts/{res.json()['attempt_id']}/").json()
    assert len(data["questions"]) == 4
    for q in data["questions"]:
        assert "is_correct" not in str(q)
        assert "accepted_answers" not in q and "accepted_answers" not in q["config"]


def test_full_flow_auto_and_manual_grading(api, built_exam, student_a, instructor_a):
    exam = built_exam["exam"]
    attempt_id = start(api, student_a, exam).json()["attempt_id"]
    mcq, cb = built_exam["mcq"], built_exam["cb"]
    s = api(student_a)
    res = s.patch(f"{BASE}/my-attempts/{attempt_id}/answers/", {"answers": [
        {"question": mcq["id"], "selected_options": [mcq["options"][1]["id"]]},
        {"question": cb["id"], "selected_options": [cb["options"][0]["id"]]},
        {"question": built_exam["short"]["id"], "text_answer": "  dhaka "},
        {"question": built_exam["para"]["id"], "text_answer": "Because...", "flagged": True},
    ]}, format="json")
    assert res.status_code == 200, res.content
    sub = s.post(f"{BASE}/my-attempts/{attempt_id}/submit/").json()
    assert sub["status"] == "submitted"
    assert sub["result_visible"] is False  # paragraph pending review
    attempt = ExamAttempt.objects.get(pk=attempt_id)
    assert attempt.auto_score == Decimal("4.00")  # 2 + 1 (partial) + 1
    assert attempt.needs_review

    # autosave after submit is rejected
    assert s.patch(f"{BASE}/my-attempts/{attempt_id}/answers/", {"answers": []},
                   format="json").status_code == 409

    g = api(instructor_a)
    rows = results(g.get(f"{BASE}/attempts/?exam={exam.pk}&needs_review=true"))
    assert [r["id"] for r in rows] == [attempt_id]
    detail = g.get(f"{BASE}/attempts/{attempt_id}/").json()
    para_answer = next(i["answer"] for i in detail["items"] if i["question"]["id"] == built_exam["para"]["id"])
    # out of bounds
    bad = g.post(f"{BASE}/attempts/{attempt_id}/grade/", {"answers": [
        {"id": para_answer["id"], "marks_awarded": "5"}]}, format="json")
    assert bad.status_code == 400
    ok = g.post(f"{BASE}/attempts/{attempt_id}/grade/", {"answers": [
        {"id": para_answer["id"], "marks_awarded": "2.5", "feedback": "Good"}]}, format="json")
    assert ok.status_code == 200
    assert ok.json()["status"] == "graded"
    attempt.refresh_from_db()
    assert attempt.score == Decimal("6.50")
    assert AuditLog.objects.filter(action="exam.grade").exists()

    result = s.get(f"{BASE}/my-exams/{exam.pk}/result/").json()
    assert result["result_visible"] is True
    assert Decimal(result["score"]) == Decimal("6.50")
    assert "is_correct" not in str(result["questions"])  # show_correct_answers off

    analytics = g.get(f"{BASE}/exams/{exam.pk}/analytics/").json()
    q_mcq = next(q for q in analytics["questions"] if q["id"] == mcq["id"])
    assert q_mcq["correct_pct"] == 100.0
    assert analytics["counts"]["graded"] == 1


def test_attempt_limit_and_resume(api, built_exam, student_a):
    exam = built_exam["exam"]
    first = start(api, student_a, exam)
    again = start(api, student_a, exam)
    assert again.status_code == 200 and again.json()["attempt_id"] == first.json()["attempt_id"]
    api(student_a).post(f"{BASE}/my-attempts/{first.json()['attempt_id']}/submit/")
    third = start(api, student_a, exam)
    assert third.status_code == 400 and third.json()["code"] == "no_attempts"


def test_other_student_cannot_read_attempt(api, built_exam, student_a, other_student):
    attempt_id = start(api, student_a, built_exam["exam"]).json()["attempt_id"]
    assert api(other_student).get(f"{BASE}/my-attempts/{attempt_id}/").status_code == 404


def test_window_enforced(api, built_exam, student_a):
    exam = built_exam["exam"]
    exam.opens_at = timezone.now() + datetime.timedelta(hours=1)
    exam.save()
    res = start(api, student_a, exam)
    assert res.status_code == 400 and res.json()["code"] == "not_open"
    assert api(student_a).get(f"{BASE}/my-exams/").json()[0]["state"] == "upcoming"


def test_timer_deadline_and_lazy_auto_submit(api, built_exam, student_a):
    exam = built_exam["exam"]
    exam.duration_minutes = 10
    exam.closes_at = timezone.now() + datetime.timedelta(minutes=5)
    exam.save()
    attempt_id = start(api, student_a, exam).json()["attempt_id"]
    attempt = ExamAttempt.objects.get(pk=attempt_id)
    assert attempt.deadline_at == exam.closes_at  # min(started+duration, closes_at)

    ExamAttempt.objects.filter(pk=attempt_id).update(deadline_at=timezone.now() - datetime.timedelta(minutes=2))
    res = api(student_a).patch(f"{BASE}/my-attempts/{attempt_id}/answers/", {"answers": [
        {"question": built_exam["mcq"]["id"], "selected_options": []}]}, format="json")
    assert res.status_code == 409
    attempt.refresh_from_db()
    assert attempt.status != ExamAttempt.STATUS_IN_PROGRESS and attempt.auto_submitted


def test_management_command_closes_expired(api, built_exam, student_a):
    attempt_id = start(api, student_a, built_exam["exam"]).json()["attempt_id"]
    ExamAttempt.objects.filter(pk=attempt_id).update(deadline_at=timezone.now() - datetime.timedelta(hours=1))
    call_command("close_expired_attempts")
    assert ExamAttempt.objects.get(pk=attempt_id).auto_submitted


def test_results_manual_visibility_and_release(api, exam, instructor_a, student_a):
    c = api(instructor_a)
    q = add_q(c, exam, options=[{"text": "a", "is_correct": True}, {"text": "b"}], explanation="Because a")
    exam.results_visibility = Exam.RESULTS_MANUAL
    exam.show_correct_answers = True
    exam.save()
    c.post(f"{BASE}/exams/{exam.pk}/publish/")
    attempt_id = start(api, student_a, exam).json()["attempt_id"]
    s = api(student_a)
    sub = s.post(f"{BASE}/my-attempts/{attempt_id}/submit/", {"answers": [
        {"question": q["id"], "selected_options": [q["options"][0]["id"]]}]}, format="json").json()
    assert sub["status"] == "graded" and sub["result_visible"] is False and sub["score"] is None
    assert api(student_a).get(f"{BASE}/my-exams/").json()[0]["state"] == "submitted"
    assert c.post(f"{BASE}/exams/{exam.pk}/release-results/").status_code == 200
    result = s.get(f"{BASE}/my-exams/{exam.pk}/result/").json()
    assert result["result_visible"] and Decimal(result["score"]) == Decimal("1.00")
    assert result["questions"][0]["options"][0]["is_correct"] is True
    assert result["questions"][0]["explanation"] == "Because a"
    assert Notification.objects.filter(kind="result_published", recipient=student_a).exists()


def test_negative_marking_and_random_draw(api, exam, instructor_a, student_a):
    c = api(instructor_a)
    for i in range(5):
        add_q(c, exam, prompt=f"Q{i}", negative_marks="0.25",
              options=[{"text": "a", "is_correct": True}, {"text": "b"}])
    c.patch(f"{BASE}/exams/{exam.pk}/", {"questions_per_attempt": 2, "shuffle_options": True}, format="json")
    c.post(f"{BASE}/exams/{exam.pk}/publish/")
    exam.refresh_from_db()
    assert exam.total_marks == Decimal("2.00")
    attempt_id = start(api, student_a, exam).json()["attempt_id"]
    data = api(student_a).get(f"{BASE}/my-attempts/{attempt_id}/").json()
    assert len(data["questions"]) == 2
    q = data["questions"][0]
    wrong = next(o["id"] for o in q["options"] if o["text"] == "b")
    api(student_a).patch(f"{BASE}/my-attempts/{attempt_id}/answers/", {"answers": [
        {"question": q["id"], "selected_options": [wrong]}]}, format="json")
    api(student_a).post(f"{BASE}/my-attempts/{attempt_id}/submit/")
    attempt = ExamAttempt.objects.get(pk=attempt_id)
    assert attempt.auto_score == Decimal("-0.25")
    assert attempt.score == Decimal("0.00")  # clamped
    assert attempt.max_score == Decimal("2.00")


def test_share_link_resolves_only_for_enrolled(api, built_exam, instructor_a, student_a, inst_a):
    exam = built_exam["exam"]
    token = api(instructor_a).post(f"{BASE}/exams/{exam.pk}/share-link/").json()["share_token"]
    assert api(student_a).get(f"{BASE}/my-exams/share/{token}/").json()["exam_id"] == exam.pk
    outsider = make_user("student_o2", "student", inst_a)
    assert api(outsider).get(f"{BASE}/my-exams/share/{token}/").status_code == 404


def test_grader_cross_institution_denied(api, built_exam, student_a, admin_b):
    attempt_id = start(api, student_a, built_exam["exam"]).json()["attempt_id"]
    api(student_a).post(f"{BASE}/my-attempts/{attempt_id}/submit/")
    assert api(admin_b).get(f"{BASE}/attempts/{attempt_id}/").status_code == 404
    assert api(admin_b).post(f"{BASE}/attempts/{attempt_id}/grade/", {}, format="json").status_code == 404


def test_close_auto_submits_running_attempts(api, built_exam, student_a, instructor_a):
    attempt_id = start(api, student_a, built_exam["exam"]).json()["attempt_id"]
    api(instructor_a).post(f"{BASE}/exams/{built_exam['exam'].pk}/close/")
    assert ExamAttempt.objects.get(pk=attempt_id).status != ExamAttempt.STATUS_IN_PROGRESS


def test_builder_can_add_blank_question_draft(api, exam, instructor_a):
    """The builder's "Add question" posts an empty prompt with two empty options."""
    res = api(instructor_a).post(f"{BASE}/questions/", {
        "exam": exam.pk, "section": None, "type": "mcq", "prompt": "", "marks": 1, "required": True,
        "options": [{"text": "", "is_correct": False}, {"text": "", "is_correct": False}],
    }, format="json")
    assert res.status_code == 201, res.data
    assert len(res.data["options"]) == 2


def test_publish_rejects_blank_drafts(api, exam, instructor_a):
    c = api(instructor_a)
    c.post(f"{BASE}/questions/", {
        "exam": exam.pk, "type": "mcq", "prompt": "",
        "options": [{"text": "", "is_correct": False}, {"text": "", "is_correct": False}],
    }, format="json")
    res = c.post(f"{BASE}/exams/{exam.pk}/publish/")
    assert res.status_code == 400
