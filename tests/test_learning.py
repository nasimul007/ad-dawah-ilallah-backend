"""Learning app: scoping, progress math, notes/bookmarks, certificates, public verification."""
import datetime

import pytest
from django.utils import timezone

from academics.models import CourseResult
from analytics.models import AuditLog
from courses.models import CourseContent, Module
from engagement.models import Notification
from learning.models import Certificate, LearningActivity, LessonNote, LessonProgress
from tests.conftest import make_user, results

pytestmark = pytest.mark.django_db

BASE = "/api/learning"


@pytest.fixture
def lessons(academic_setup):
    course = academic_setup["course"]
    m1 = Module.objects.create(course=course, title="Intro", order=1)
    m2 = Module.objects.create(course=course, title="Core", order=2)
    return [
        CourseContent.objects.create(module=m1, title="Welcome", content_type="video", order=1,
                                     file_url="https://youtu.be/abc", is_free=True),
        CourseContent.objects.create(module=m1, title="Reading", content_type="text", order=2, content="Hello"),
        CourseContent.objects.create(module=m2, title="Deep dive", content_type="video", order=1,
                                     file_url="https://cdn.example.com/v.mp4"),
        CourseContent.objects.create(module=m2, title="Summary", content_type="text", order=2),
    ]


@pytest.fixture
def outsider(inst_a):
    return make_user("outsider", "student", inst_a)


# ── Scoping ──────────────────────────────────────────────────────────────────

def test_outline_for_enrolled_learner(api, student_a, lessons, academic_setup):
    r = api(student_a).get(f"{BASE}/courses/{academic_setup['course'].id}/")
    assert r.status_code == 200
    data = r.json()
    assert data["access"] == "full"
    assert [m["total"] for m in data["modules"]] == [2, 2]
    assert data["offering"]["id"] == academic_setup["offering"].id
    assert all(not lesson["locked"] for m in data["modules"] for lesson in m["lessons"])


def test_outline_preview_only_unlocks_free_lessons(api, outsider, lessons, academic_setup):
    course = academic_setup["course"]
    course.is_published = True
    course.save()
    data = api(outsider).get(f"{BASE}/courses/{course.id}/").json()
    assert data["access"] == "preview"
    flat = [lesson for m in data["modules"] for lesson in m["lessons"]]
    assert [lesson["locked"] for lesson in flat] == [False, True, True, True]
    assert flat[1]["content"] is None and flat[2]["file_url"] is None


def test_outline_forbidden_without_enrollment_or_free(api, outsider, lessons, academic_setup):
    # unpublished course -> no preview
    r = api(outsider).get(f"{BASE}/courses/{academic_setup['course'].id}/")
    assert r.status_code == 403


def test_cannot_track_progress_on_inaccessible_lesson(api, outsider, lessons):
    r = api(outsider).post(f"{BASE}/progress/heartbeat/", {"content": lessons[1].id, "position_seconds": 10})
    assert r.status_code == 400
    assert not LessonProgress.objects.filter(user=outsider).exists()


def test_inactive_enrollment_loses_access(api, student_a, lessons, academic_setup):
    academic_setup["enrollment"].status = "dropped"
    academic_setup["enrollment"].save()
    r = api(student_a).post(f"{BASE}/progress/complete/", {"content": lessons[1].id})
    assert r.status_code == 400


def test_notes_and_bookmarks_are_private(api, student_a, other_student, lessons):
    r = api(student_a).post(f"{BASE}/notes/", {"content": lessons[0].id, "body": "Key point", "video_seconds": 42})
    assert r.status_code == 201, r.content
    note_id = r.json()["id"]
    assert api(other_student).get(f"{BASE}/notes/{note_id}/").status_code == 404
    assert results(api(other_student).get(f"{BASE}/notes/")) == []
    assert api(other_student).delete(f"{BASE}/notes/{note_id}/").status_code == 404
    mine = results(api(student_a).get(f"{BASE}/notes/", {"content": lessons[0].id}))
    assert [n["video_seconds"] for n in mine] == [42]

    assert api(student_a).post(f"{BASE}/bookmarks/", {"content": lessons[2].id}).status_code == 201
    assert api(student_a).post(f"{BASE}/bookmarks/", {"content": lessons[2].id}).status_code == 400
    assert results(api(other_student).get(f"{BASE}/bookmarks/")) == []


def test_note_cannot_be_moved_to_another_lesson(api, student_a, lessons):
    note = LessonNote.objects.create(user=student_a, content=lessons[0], body="x")
    api(student_a).patch(f"{BASE}/notes/{note.id}/", {"content": lessons[1].id, "body": "y"}, format="json")
    note.refresh_from_db()
    assert note.content_id == lessons[0].id and note.body == "y"


# ── Progress math ────────────────────────────────────────────────────────────

def test_heartbeat_computes_percent_and_auto_completes(api, student_a, lessons):
    c = api(student_a)
    r = c.post(f"{BASE}/progress/heartbeat/", {"content": lessons[0].id, "position_seconds": 30,
                                               "duration_seconds": 100, "delta_seconds": 15})
    assert r.status_code == 200
    assert r.json()["progress_percent"] == 30
    assert r.json()["status"] == "in_progress"

    # seeking backwards never lowers percent
    r = c.post(f"{BASE}/progress/heartbeat/", {"content": lessons[0].id, "position_seconds": 5, "delta_seconds": 15})
    assert r.json()["progress_percent"] == 30
    assert r.json()["last_position_seconds"] == 5

    r = c.post(f"{BASE}/progress/heartbeat/", {"content": lessons[0].id, "position_seconds": 91, "delta_seconds": 15})
    body = r.json()
    assert body["status"] == "completed" and body["progress_percent"] == 100 and body["completed_at"]
    assert body["time_spent_seconds"] == 45
    act = LearningActivity.objects.get(user=student_a)
    assert act.seconds == 45 and act.lessons_completed == 1


def test_heartbeat_delta_is_capped(api, student_a, lessons):
    r = api(student_a).post(f"{BASE}/progress/heartbeat/", {"content": lessons[0].id, "delta_seconds": 3600})
    assert r.json()["time_spent_seconds"] == 120


def test_mark_complete_incomplete_and_summary(api, student_a, lessons, academic_setup):
    c = api(student_a)
    for lesson in lessons[:2]:
        assert c.post(f"{BASE}/progress/complete/", {"content": lesson.id}).status_code == 200
    data = c.get(f"{BASE}/courses/{academic_setup['course'].id}/").json()
    assert data["summary"]["completed_lessons"] == 2
    assert data["summary"]["percent"] == 50
    assert data["summary"]["next_lesson"]["id"] == lessons[2].id
    assert [m["completed"] for m in data["modules"]] == [2, 0]

    r = c.post(f"{BASE}/progress/incomplete/", {"content": lessons[1].id})
    assert r.json()["status"] == "in_progress" and r.json()["completed_at"] is None
    data = c.get(f"{BASE}/courses/{academic_setup['course'].id}/").json()
    assert data["summary"]["percent"] == 25
    # the touched-but-unfinished lesson is where we resume
    assert data["summary"]["next_lesson"]["id"] == lessons[1].id


def test_continue_and_stats(api, student_a, lessons):
    c = api(student_a)
    c.post(f"{BASE}/progress/heartbeat/", {"content": lessons[2].id, "position_seconds": 50,
                                           "duration_seconds": 200, "delta_seconds": 30})
    items = c.get(f"{BASE}/continue/").json()
    assert len(items) == 1
    assert items[0]["next_lesson"]["id"] == lessons[2].id
    assert items[0]["next_lesson"]["position_seconds"] == 50
    stats = c.get(f"{BASE}/stats/").json()
    assert stats["streak_days"] == 1 and stats["week_seconds"] == 30 and stats["active_today"]


def test_streak_counts_consecutive_days(student_a):
    from learning.services import learning_stats
    today = timezone.localdate()
    for d in (1, 2, 4):
        LearningActivity.objects.create(user=student_a, date=today - datetime.timedelta(days=d), seconds=60)
    assert learning_stats(student_a)["streak_days"] == 2


# ── Certificates ─────────────────────────────────────────────────────────────

def _complete_all(user, lessons):
    for lesson in lessons:
        LessonProgress.objects.create(user=user, content=lesson, status="completed", progress_percent=100,
                                      completed_at=timezone.now())


def test_eligibility_and_issue(api, admin_a, student_a, other_student, lessons, academic_setup):
    _complete_all(student_a, lessons)
    offering = academic_setup["offering"]
    r = api(admin_a).get(f"{BASE}/certificates/eligibility/", {"course_offering": offering.id})
    assert r.status_code == 200
    rows = {row["student"]["id"]: row for row in r.json()["results"]}
    assert rows[student_a.id]["eligible"] and rows[student_a.id]["completion_percent"] == 100
    assert not rows[other_student.id]["eligible"]

    r = api(admin_a).post(f"{BASE}/certificates/issue/", {"course_offering": offering.id}, format="json")
    assert r.status_code == 200
    body = r.json()
    assert len(body["issued"]) == 1 and len(body["skipped"]) == 1
    cert = Certificate.objects.get(student=student_a)
    assert cert.course_title == "Aqeedah 101" and cert.institution_name == "Institution A"
    assert len(cert.code) == 10
    assert Notification.objects.filter(recipient=student_a, kind="certificate_issued").exists()
    assert AuditLog.objects.filter(action="certificate.issue").count() == 1

    # issuing again is a no-op
    again = api(admin_a).post(f"{BASE}/certificates/issue/", {"course_offering": offering.id}, format="json").json()
    assert again["issued"] == [] and again["unchanged"] == [cert.id]


def test_published_fail_result_blocks_and_grade_snapshot(api, admin_a, student_a, lessons, academic_setup):
    _complete_all(student_a, lessons)
    enr = academic_setup["enrollment"]
    res = CourseResult.objects.create(enrollment=enr, total_marks=30, grade="F", result_status="fail",
                                      published_at=timezone.now())
    from learning.services import eligibility
    assert eligibility(enr)["eligible"] is False
    res.result_status, res.grade = "pass", "A"
    res.save()
    api(admin_a).post(f"{BASE}/certificates/issue/", {"enrollments": [enr.id]}, format="json")
    assert Certificate.objects.get(enrollment=enr).grade == "A"


def test_force_issue(api, admin_a, other_student, academic_setup):
    enr = academic_setup["other_enrollment"]
    r = api(admin_a).post(f"{BASE}/certificates/issue/", {"enrollments": [enr.id], "force": True}, format="json")
    assert len(r.json()["issued"]) == 1


def test_certificate_management_requires_permission_and_institution(
    api, student_a, instructor_a, admin_b, academic_setup
):
    offering = academic_setup["offering"]
    for user in (student_a, instructor_a):
        assert api(user).post(f"{BASE}/certificates/issue/", {"course_offering": offering.id},
                              format="json").status_code == 403
        assert api(user).get(f"{BASE}/certificates/eligibility/",
                             {"course_offering": offering.id}).status_code == 403
    assert api(admin_b).get(f"{BASE}/certificates/eligibility/",
                            {"course_offering": offering.id}).status_code == 403
    assert api(admin_b).post(f"{BASE}/certificates/issue/", {"enrollments": [academic_setup["enrollment"].id],
                                                             "force": True}, format="json").status_code == 403


def test_students_list_only_their_certificates(api, admin_a, admin_b, student_a, other_student, academic_setup):
    api(admin_a).post(f"{BASE}/certificates/issue/", {"course_offering": academic_setup["offering"].id,
                                                      "force": True}, format="json")
    mine = results(api(student_a).get(f"{BASE}/certificates/"))
    assert [c["student"] for c in mine] == [student_a.id]
    assert len(results(api(admin_a).get(f"{BASE}/certificates/"))) == 2
    assert results(api(admin_b).get(f"{BASE}/certificates/")) == []


def test_revoke_and_public_verification(api, admin_a, admin_b, student_a, academic_setup):
    enr = academic_setup["enrollment"]
    api(admin_a).post(f"{BASE}/certificates/issue/", {"enrollments": [enr.id], "force": True}, format="json")
    cert = Certificate.objects.get(enrollment=enr)

    r = api().get(f"{BASE}/verify/{cert.code.lower()}/")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "valid"
    assert set(data) == {"code", "status", "student_name", "course_title", "institution_name", "issue_date"}

    assert api(admin_b).post(f"{BASE}/certificates/{cert.id}/revoke/", {}).status_code == 404
    assert api(student_a).post(f"{BASE}/certificates/{cert.id}/revoke/", {}).status_code == 403
    r = api(admin_a).post(f"{BASE}/certificates/{cert.id}/revoke/", {"reason": "Issued in error"})
    assert r.status_code == 200 and r.json()["is_revoked"]
    assert AuditLog.objects.filter(action="certificate.revoke").exists()

    data = api().get(f"{BASE}/verify/{cert.code}/").json()
    assert data == {"code": cert.code, "status": "revoked"}

    r = api().get(f"{BASE}/verify/NOPE123456/")
    assert r.status_code == 404 and r.json() == {"status": "not_found"}

    # re-issuing restores the same code
    api(admin_a).post(f"{BASE}/certificates/issue/", {"enrollments": [enr.id], "force": True}, format="json")
    cert.refresh_from_db()
    assert not cert.is_revoked
