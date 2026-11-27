"""Gradebook: result board scoping, exam visibility, ranking ties, leaderboard opt-out, grading."""
import datetime
from decimal import Decimal

import pytest
from django.utils import timezone

from academics.models import (
    AssessmentResult, Assignment, AssignmentSubmission, CourseEnrollment, CourseResult,
)
from engagement.models import Notification
from exams.models import Exam, ExamAttempt
from gradebook.models import LeaderboardPreference
from gradebook.services import competition_rank, letter_for
from tests.conftest import make_user

pytestmark = pytest.mark.django_db


def _course(board, offering_id):
    return next(c for c in board["courses"] if c["offering"]["id"] == offering_id)


def _item(course, key):
    return next(i for i in course["items"] if i["key"] == key)


@pytest.fixture
def graded(academic_setup, student_a, other_student, instructor_a):
    s = academic_setup
    a = s["assignment"]
    sub_a = AssignmentSubmission.objects.create(assignment=a, student=student_a, text_answer="mine",
                                                marks_obtained=Decimal("8"), feedback="Good")
    sub_o = AssignmentSubmission.objects.create(assignment=a, student=other_student, text_answer="theirs",
                                                marks_obtained=Decimal("6"))
    AssessmentResult.objects.create(assessment=s["assessment"], enrollment=s["enrollment"],
                                    marks_obtained=Decimal("40"))
    AssessmentResult.objects.create(assessment=s["assessment"], enrollment=s["other_enrollment"],
                                    marks_obtained=Decimal("30"))
    return {**s, "sub_a": sub_a, "sub_o": sub_o}


def _exam(offering, inst, **kw):
    defaults = dict(institution=inst, course_offering=offering, title="Quiz exam",
                    status=Exam.STATUS_PUBLISHED, total_marks=Decimal("20"),
                    results_visibility=Exam.RESULTS_MANUAL)
    defaults.update(kw)
    return Exam.objects.create(**defaults)


# ── helpers ────────────────────────────────────────────────────────────────

def test_competition_rank_ties():
    assert competition_rank([("a", 90), ("b", 80), ("c", 90), ("d", 70), ("e", None)]) == {
        "a": 1, "c": 1, "b": 3, "d": 4,
    }


def test_letter_scale():
    assert letter_for(85) == ("A+", 4.0)
    assert letter_for(40) == ("D", 2.0)
    assert letter_for(39.9) == ("F", 0.0)
    assert letter_for(None) == (None, None)


# ── student board ──────────────────────────────────────────────────────────

def test_student_board_shows_only_own_marks(api, student_a, graded):
    data = api(student_a).get("/api/gradebook/me/").json()
    course = _course(data, graded["offering"].pk)
    item = _item(course, f"assignment:{graded['assignment'].pk}")
    assert item["status"] == "graded"
    assert item["score"] == 8.0
    assert item["feedback"] == "Good"
    # class average is aggregate only; no other student's row is exposed
    assert item["class_average_percent"] == 70.0
    assert "theirs" not in str(data)
    # equal weighting: (80 + 80) / 2
    assert course["total"]["percent"] == 80.0
    assert course["rank"] == 1
    assert course["class_size"] == 2


def test_weighted_total(api, student_a, graded):
    a = graded["assessment"]
    a.weight_percent = Decimal("75")
    a.save()
    # assessment 80% (weight 75), assignment 80% (weight 25)
    graded["sub_a"].marks_obtained = Decimal("4")  # 40%
    graded["sub_a"].save()
    course = _course(api(student_a).get("/api/gradebook/me/").json(), graded["offering"].pk)
    assert course["total"]["percent"] == pytest.approx(0.75 * 80 + 0.25 * 40)


def test_late_penalty_and_missing(api, student_a, graded):
    a = graded["assignment"]
    a.allow_late_submission = True
    a.late_penalty_percent = Decimal("50")
    a.due_at = timezone.now() - datetime.timedelta(days=1)
    a.save()
    AssignmentSubmission.objects.filter(pk=graded["sub_a"].pk).update(submitted_at=timezone.now())
    Assignment.objects.create(course_offering=graded["offering"], title="Old", type="homework",
                              max_marks=Decimal("10"), due_at=timezone.now() - datetime.timedelta(days=3))
    course = _course(api(student_a).get("/api/gradebook/me/").json(), graded["offering"].pk)
    item = _item(course, f"assignment:{a.pk}")
    assert item["is_late"] and item["score"] == 4.0
    assert course["total"]["counts"]["missing"] == 1


def test_unpublished_exam_result_hidden_from_student(api, student_a, inst_a, graded):
    exam = _exam(graded["offering"], inst_a)
    ExamAttempt.objects.create(exam=exam, student=student_a, status=ExamAttempt.STATUS_GRADED,
                               score=Decimal("18"), max_score=Decimal("20"),
                               submitted_at=timezone.now(), feedback="secret")
    course = _course(api(student_a).get("/api/gradebook/me/").json(), graded["offering"].pk)
    item = _item(course, f"exam:{exam.pk}")
    assert item["status"] == "pending"
    assert item["score"] is None and item["feedback"] == ""

    exam.results_published = True
    exam.save()
    course = _course(api(student_a).get("/api/gradebook/me/").json(), graded["offering"].pk)
    item = _item(course, f"exam:{exam.pk}")
    assert item["status"] == "graded" and item["percent"] == 90.0


def test_draft_exam_not_listed(api, student_a, inst_a, graded):
    exam = _exam(graded["offering"], inst_a, status=Exam.STATUS_DRAFT)
    course = _course(api(student_a).get("/api/gradebook/me/").json(), graded["offering"].pk)
    assert all(i["key"] != f"exam:{exam.pk}" for i in course["items"])


def test_published_course_result_only(api, student_a, graded):
    res = CourseResult.objects.create(enrollment=graded["enrollment"], total_marks=Decimal("80"),
                                      grade="A+", result_status="pass")
    course = _course(api(student_a).get("/api/gradebook/me/").json(), graded["offering"].pk)
    assert course["published_result"] is None
    res.published_at = timezone.now()
    res.save()
    course = _course(api(student_a).get("/api/gradebook/me/").json(), graded["offering"].pk)
    assert course["published_result"]["grade"] == "A+"


# ── staff gradebook ────────────────────────────────────────────────────────

def test_student_cannot_open_staff_gradebook(api, student_a, graded):
    assert api(student_a).get(f"/api/gradebook/offerings/{graded['offering'].pk}/").status_code == 403


def test_other_institution_admin_cannot_open_gradebook(api, admin_b, graded):
    assert api(admin_b).get(f"/api/gradebook/offerings/{graded['offering'].pk}/").status_code == 403


def test_instructor_matrix_and_csv(api, instructor_a, inst_a, student_a, graded):
    exam = _exam(graded["offering"], inst_a)
    ExamAttempt.objects.create(exam=exam, student=student_a, status=ExamAttempt.STATUS_GRADED,
                               score=Decimal("10"), max_score=Decimal("20"), submitted_at=timezone.now())
    resp = api(instructor_a).get(f"/api/gradebook/offerings/{graded['offering'].pk}/")
    assert resp.status_code == 200
    data = resp.json()
    assert data["stats"]["students"] == 2
    row = next(r for r in data["rows"] if r["student"]["id"] == student_a.pk)
    # staff see unreleased exam scores
    assert row["cells"][f"exam:{exam.pk}"]["score"] == 10.0
    assert row["cells"][f"exam:{exam.pk}"]["released"] is False
    csv_resp = api(instructor_a).get(f"/api/gradebook/offerings/{graded['offering'].pk}/export.csv")
    assert csv_resp.status_code == 200
    assert "Student" in csv_resp.content.decode("utf-8-sig").splitlines()[0]


def test_calculate_and_publish_results(api, instructor_a, student_a, graded):
    off = graded["offering"].pk
    assert api(instructor_a).post(f"/api/gradebook/offerings/{off}/calculate-results/").status_code == 200
    res = CourseResult.objects.get(enrollment=graded["enrollment"])
    assert res.grade == "A+" and res.result_status == "pass" and res.published_at is None
    assert api(instructor_a).post(f"/api/gradebook/offerings/{off}/publish-results/").json()["count"] == 2
    assert Notification.objects.filter(recipient=student_a, kind="result_published").exists()


# ── grading ────────────────────────────────────────────────────────────────

def test_bulk_grade_notifies_and_bounds(api, instructor_a, student_a, graded):
    sub = graded["sub_a"]
    bad = api(instructor_a).post("/api/gradebook/submissions/grade/", {
        "grades": [{"submission": sub.pk, "marks_obtained": "11"}]}, format="json")
    assert bad.status_code == 400
    ok = api(instructor_a).post("/api/gradebook/submissions/grade/", {
        "grades": [{"submission": sub.pk, "marks_obtained": "9.5", "feedback": "Great"}]}, format="json")
    assert ok.status_code == 200
    sub.refresh_from_db()
    assert sub.marks_obtained == Decimal("9.5") and sub.graded_by == instructor_a
    assert Notification.objects.filter(recipient=student_a, kind="assignment_graded").exists()
    from analytics.models import AuditLog
    assert AuditLog.objects.filter(action="assignment.grade").exists()


def test_student_cannot_bulk_grade(api, student_a, graded):
    resp = api(student_a).post("/api/gradebook/submissions/grade/", {
        "grades": [{"submission": graded["sub_a"].pk, "marks_obtained": "10"}]}, format="json")
    assert resp.status_code == 403


def test_grading_view_roster(api, instructor_a, graded):
    data = api(instructor_a).get(f"/api/gradebook/assignments/{graded['assignment'].pk}/grading/").json()
    assert len(data["roster"]) == 2 and data["can_grade"] is True


def test_return_for_revision_and_resubmit(api, instructor_a, student_a, other_student, graded):
    sub = graded["sub_a"]
    assert api(instructor_a).post(f"/api/gradebook/submissions/{sub.pk}/return/",
                                  {"note": "Add sources"}, format="json").status_code == 200
    sub.refresh_from_db()
    assert sub.marks_obtained is None
    course = _course(api(student_a).get("/api/gradebook/me/").json(), graded["offering"].pk)
    assert _item(course, f"assignment:{graded['assignment'].pk}")["status"] == "returned"
    # someone else can't resubmit it
    assert api(other_student).post(f"/api/gradebook/submissions/{sub.pk}/resubmit/",
                                   {"text_answer": "x"}, format="json").status_code == 403
    assert api(student_a).post(f"/api/gradebook/submissions/{sub.pk}/resubmit/",
                               {"text_answer": "v2"}, format="json").status_code == 200
    sub.refresh_from_db()
    assert sub.text_answer == "v2"


def test_assignment_create_notifies_students(api, instructor_a, student_a, academic_setup):
    resp = api(instructor_a).post("/api/academics/assignments/", {
        "course_offering": academic_setup["offering"].pk, "title": "New one", "type": "homework",
        "max_marks": "10", "due_at": (timezone.now() + datetime.timedelta(days=3)).isoformat(),
    }, format="json")
    assert resp.status_code == 201, resp.content
    assert Notification.objects.filter(recipient=student_a, kind="assignment_published").exists()


# ── leaderboard ────────────────────────────────────────────────────────────

def test_leaderboard_ties_and_breakdown(api, student_a, other_student, graded):
    graded["sub_o"].marks_obtained = Decimal("8")
    graded["sub_o"].save()
    AssessmentResult.objects.filter(enrollment=graded["other_enrollment"]).update(marks_obtained=Decimal("40"))
    data = api(student_a).get(
        f"/api/gradebook/leaderboard/?scope=offering&offering={graded['offering'].pk}").json()
    assert [e["rank"] for e in data["entries"]] == [1, 1]
    assert data["me"]["is_me"] and "graded_points" in data["me"]["breakdown"]
    # both on time (due in the future) -> same bonuses
    assert data["entries"][0]["score"] == data["entries"][1]["score"]


def test_leaderboard_opt_out(api, student_a, other_student, instructor_a, graded):
    LeaderboardPreference.objects.create(user=other_student, show_name=False)
    url = f"/api/gradebook/leaderboard/?scope=offering&offering={graded['offering'].pk}"
    entries = api(student_a).get(url).json()["entries"]
    other = next(e for e in entries if not e["is_me"])
    assert other["name"] == "Anonymous learner" and other["user_id"] is None
    # staff still see the name
    staff_entries = api(instructor_a).get(url).json()["entries"]
    assert any(e["name"] == other_student.full_name for e in staff_entries)
    # the student sees their own name
    mine = api(other_student).get(url).json()["me"]
    assert mine["name"] == other_student.full_name


def test_leaderboard_scoping(api, student_a, inst_a, graded):
    outsider = make_user("outsider", "student", inst_a)
    url = f"/api/gradebook/leaderboard/?scope=offering&offering={graded['offering'].pk}"
    assert api(outsider).get(url).status_code == 403
    assert api(outsider).get(
        f"/api/gradebook/leaderboard/?scope=course&course={graded['course'].pk}").status_code == 403
    assert api(student_a).get(
        f"/api/gradebook/leaderboard/?scope=course&course={graded['course'].pk}").status_code == 200


def test_leaderboard_counts_started_draft_offering_in_wide_scopes(api, student_a, graded):
    """A batch left in "draft" after it started still ranks on course/institution boards
    (the offering board already counts it); a not-yet-started draft does not."""
    off = graded["offering"]
    off.status = "draft"
    off.start_date = timezone.localdate() - datetime.timedelta(days=10)
    off.save()
    c = api(student_a)
    for url in (f"/api/gradebook/leaderboard/?scope=course&course={graded['course'].pk}",
                "/api/gradebook/leaderboard/?scope=institution"):
        assert c.get(url).json()["participants"] == 2, url
    off.start_date = timezone.localdate() + datetime.timedelta(days=10)
    off.save()
    assert c.get("/api/gradebook/leaderboard/?scope=institution").json()["participants"] == 0


def test_leaderboard_excludes_unreleased_exam(api, student_a, inst_a, graded):
    exam = _exam(graded["offering"], inst_a)
    url = f"/api/gradebook/leaderboard/?scope=offering&offering={graded['offering'].pk}"
    before = api(student_a).get(url).json()["me"]["score"]
    ExamAttempt.objects.create(exam=exam, student=student_a, status=ExamAttempt.STATUS_GRADED,
                               score=Decimal("20"), max_score=Decimal("20"), submitted_at=timezone.now())
    assert api(student_a).get(url).json()["me"]["score"] == before


def test_leaderboard_preference_endpoint(api, student_a):
    c = api(student_a)
    assert c.get("/api/gradebook/leaderboard/preference/").json() == {"show_name": True}
    assert c.put("/api/gradebook/leaderboard/preference/", {"show_name": False}, format="json").status_code == 200
    assert LeaderboardPreference.objects.get(user=student_a).show_name is False


def test_pending_enrollment_not_counted_in_class(api, student_a, inst_a, graded):
    p = make_user("pending_kid", "student", inst_a)
    CourseEnrollment.objects.create(course_offering=graded["offering"], student=p, status="pending")
    course = _course(api(student_a).get("/api/gradebook/me/").json(), graded["offering"].pk)
    assert course["class_size"] == 2
