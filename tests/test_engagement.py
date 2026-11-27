import datetime
from unittest import mock

import pytest
from django.utils import timezone

from academics.models import AssignmentSubmission, CourseEnrollment
from courses.models import CourseContent, Module
from engagement.jobs import publish_scheduled_announcements, send_due_reminders
from engagement.models import (
    Announcement, CourseReview, DueReminder, LessonQuestion, Notification, NotificationPreference,
)
from engagement.services import notify
from tests.conftest import make_user, results

BASE = "/api/engagement"


@pytest.fixture
def content(academic_setup):
    module = Module.objects.create(course=academic_setup["course"], title="Intro", order=1)
    return CourseContent.objects.create(module=module, title="Lesson 1", content_type="text")


@pytest.fixture
def outsider(inst_a):
    """Student of institution A, not enrolled anywhere."""
    return make_user("outsider", "student", inst_a)


@pytest.fixture
def student_b(inst_b):
    return make_user("student_b", "student", inst_b)


# ------------------------------------------------------------------ notifications

def test_notifications_only_own_and_mark_read(api, student_a, other_student):
    notify([student_a], "system", "Hello")
    notify([other_student], "system", "Other")
    c = api(student_a)
    r = c.get(f"{BASE}/notifications/")
    assert [n["title"] for n in results(r)] == ["Hello"]
    assert c.get(f"{BASE}/notifications/unread-count/").json()["count"] == 1
    nid = results(r)[0]["id"]
    other_id = Notification.objects.get(recipient=other_student).pk
    assert c.post(f"{BASE}/notifications/{other_id}/read/").status_code == 404
    assert c.delete(f"{BASE}/notifications/{other_id}/").status_code == 404
    assert c.post(f"{BASE}/notifications/{nid}/read/").status_code == 200
    assert c.get(f"{BASE}/notifications/unread-count/").json()["count"] == 0
    notify([student_a], "qa_reply", "A")
    notify([student_a], "announcement", "B")
    assert len(results(c.get(f"{BASE}/notifications/?unread=1"))) == 2
    assert len(results(c.get(f"{BASE}/notifications/?kind=qa_reply"))) == 1
    assert c.post(f"{BASE}/notifications/mark-all-read/").json()["updated"] == 2


def test_preferences_filter_email(api, student_a, other_student, django_capture_on_commit_callbacks):
    c = api(student_a)
    r = c.patch(f"{BASE}/preferences/", {"email_groups": {"community": False}}, format="json")
    assert r.status_code == 200 and r.json()["email_groups"]["community"] is False
    assert c.patch(f"{BASE}/preferences/", {"email_groups": {"bogus": True}}, format="json").status_code == 400
    with mock.patch("engagement.tasks.send_notification_emails.apply_async") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            objs = notify([student_a, other_student], "qa_reply", "Reply", email=True)
    ids = delay.call_args[0][0][0]
    assert ids == [o.pk for o in objs if o.recipient_id == other_student.pk]
    # master switch off -> nothing queued
    NotificationPreference.objects.create(user=other_student, email_enabled=False)
    with mock.patch("engagement.tasks.send_notification_emails.apply_async") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            notify([student_a, other_student], "qa_reply", "Reply", email=True)
    delay.assert_not_called()


# ------------------------------------------------------------------ announcements

def test_announcement_scoping(api, academic_setup, admin_a, instructor_a, student_a, outsider, student_b, admin_b):
    offering = academic_setup["offering"]
    # instructor cannot post institution-wide, can post to own offering
    ci = api(instructor_a)
    assert ci.post(f"{BASE}/announcements/", {"title": "All"}, format="json").status_code == 400
    r = ci.post(f"{BASE}/announcements/", {"title": "Class", "course_offering": offering.pk}, format="json")
    assert r.status_code == 201, r.content
    # student notified, instructor (author) not
    assert Notification.objects.filter(recipient=student_a, kind="announcement").count() == 1
    assert not Notification.objects.filter(recipient=instructor_a, kind="announcement").exists()

    # admin posts institution-wide
    ca = api(admin_a)
    assert ca.post(f"{BASE}/announcements/", {"title": "Inst", "pinned": True}, format="json").status_code == 201
    # admin of B cannot target A's offering
    rb = api(admin_b).post(f"{BASE}/announcements/", {"title": "x", "course_offering": offering.pk}, format="json")
    assert rb.status_code == 400
    # scheduled one is hidden from students until published
    future = (timezone.now() + datetime.timedelta(hours=2)).isoformat()
    assert ca.post(f"{BASE}/announcements/", {"title": "Later", "publish_at": future}, format="json").status_code == 201

    # students cannot create
    assert api(student_a).post(f"{BASE}/announcements/", {"title": "no"}, format="json").status_code == 403

    titles = {a["title"] for a in results(api(student_a).get(f"{BASE}/announcements/"))}
    assert titles == {"Class", "Inst"}
    feed = results(api(student_a).get(f"{BASE}/announcements/"))
    assert feed[0]["title"] == "Inst"  # pinned first
    assert feed[0]["seen_count"] is None
    assert {a["title"] for a in results(api(outsider).get(f"{BASE}/announcements/"))} == {"Inst"}
    assert results(api(student_b).get(f"{BASE}/announcements/")) == []
    staff_titles = {a["title"] for a in results(ca.get(f"{BASE}/announcements/"))}
    assert staff_titles == {"Class", "Inst", "Later"}

    # read receipts
    inst_ann = Announcement.objects.get(title="Inst")
    assert api(student_a).post(f"{BASE}/announcements/{inst_ann.pk}/seen/").status_code == 200
    row = next(a for a in results(ca.get(f"{BASE}/announcements/")) if a["id"] == inst_ann.pk)
    assert row["seen_count"] == 1

    # instructor cannot edit admin's institution post
    assert ci.patch(f"{BASE}/announcements/{inst_ann.pk}/", {"title": "hack"}, format="json").status_code == 403


def test_scheduled_announcement_published_once(api, academic_setup, admin_a, student_a):
    ann = Announcement.objects.create(
        institution=admin_a.institution, title="Sched", author=admin_a,
        publish_at=timezone.now() - datetime.timedelta(minutes=1),
    )
    assert publish_scheduled_announcements() == 1
    assert publish_scheduled_announcements() == 0
    ann.refresh_from_db()
    assert ann.notified_at is not None
    assert Notification.objects.filter(recipient=student_a, kind="announcement").count() == 1


# ------------------------------------------------------------------ Q&A

def test_qa_access_and_flow(api, content, student_a, other_student, instructor_a, outsider, admin_b, admin_a):
    c = api(student_a)
    url = f"{BASE}/questions/?content={content.pk}"
    assert api(outsider).get(url).status_code == 403
    assert api(admin_b).get(url).status_code == 403
    assert api(outsider).post(f"{BASE}/questions/", {"content": content.pk, "title": "x"}, format="json").status_code == 403

    r = c.post(f"{BASE}/questions/", {"content": content.pk, "title": "What is tawhid?"}, format="json")
    assert r.status_code == 201, r.content
    qid = r.json()["id"]

    # instructor answers -> badge + asker notified
    ra = api(instructor_a).post(f"{BASE}/answers/", {"question": qid, "body": "Oneness."}, format="json")
    assert ra.status_code == 201, ra.content
    assert ra.json()["author_is_staff"] is True
    assert Notification.objects.filter(recipient=student_a, kind="qa_reply").count() == 1
    rb = api(other_student).post(f"{BASE}/answers/", {"question": qid, "body": "Me too"}, format="json")
    assert rb.json()["author_is_staff"] is False

    # upvote toggles, one per user
    assert api(other_student).post(f"{BASE}/questions/{qid}/upvote/").json()["upvotes"] == 1
    assert api(other_student).post(f"{BASE}/questions/{qid}/upvote/").json()["upvotes"] == 0

    # only asker/staff accept
    aid = ra.json()["id"]
    assert api(other_student).post(f"{BASE}/questions/{qid}/accept/", {"answer": aid}, format="json").status_code == 403
    acc = c.post(f"{BASE}/questions/{qid}/accept/", {"answer": aid}, format="json")
    assert acc.json()["accepted_answer"] == aid

    # edit own only
    assert api(other_student).patch(f"{BASE}/questions/{qid}/", {"title": "x"}, format="json").status_code == 403
    assert c.patch(f"{BASE}/questions/{qid}/", {"title": "Edited"}, format="json").status_code == 200

    # moderation: student cannot hide, admin can; hidden question gone for others
    assert api(other_student).post(f"{BASE}/questions/{qid}/hide/").status_code == 403
    assert api(admin_a).post(f"{BASE}/questions/{qid}/hide/").status_code == 200
    assert results(api(other_student).get(url)) == []
    assert len(results(api(admin_a).get(url))) == 1
    assert LessonQuestion.objects.get(pk=qid).is_hidden


# ------------------------------------------------------------------ reviews

def test_reviews(api, academic_setup, student_a, outsider, admin_a):
    course = academic_setup["course"]
    r = api(outsider).post(f"{BASE}/reviews/", {"course": course.pk, "rating": 5}, format="json")
    assert r.status_code == 403
    c = api(student_a)
    assert c.post(f"{BASE}/reviews/", {"course": course.pk, "rating": 6}, format="json").status_code == 400
    r = c.post(f"{BASE}/reviews/", {"course": course.pk, "rating": 4, "text": "Good"}, format="json")
    assert r.status_code == 201, r.content
    assert c.post(f"{BASE}/reviews/", {"course": course.pk, "rating": 5}, format="json").status_code == 400
    rid = r.json()["id"]
    assert api(outsider).patch(f"{BASE}/reviews/{rid}/", {"rating": 1}, format="json").status_code == 403
    assert c.patch(f"{BASE}/reviews/{rid}/", {"rating": 5}, format="json").status_code == 200

    anon = api()
    lst = anon.get(f"{BASE}/reviews/?course={course.pk}")
    assert lst.status_code == 200 and len(results(lst)) == 1
    s = anon.get(f"{BASE}/reviews/summary/?course={course.pk}").json()
    assert s["average"] == 5.0 and s["count"] == 1 and s["distribution"]["5"] == 1

    mine = c.get(f"{BASE}/reviews/mine/?course={course.pk}").json()
    assert mine["can_review"] and mine["review"]["id"] == rid
    assert api(outsider).get(f"{BASE}/reviews/mine/?course={course.pk}").json()["can_review"] is False

    assert api(outsider).post(f"{BASE}/reviews/{rid}/hide/").status_code == 403
    assert api(admin_a).post(f"{BASE}/reviews/{rid}/hide/").status_code == 200
    assert results(anon.get(f"{BASE}/reviews/?course={course.pk}")) == []
    assert anon.get(f"{BASE}/reviews/summary/?course={course.pk}").json()["count"] == 0
    assert CourseReview.objects.get(pk=rid).is_hidden


def test_dropped_student_cannot_review(api, academic_setup, student_a):
    CourseEnrollment.objects.filter(student=student_a).update(status="dropped")
    r = api(student_a).post(f"{BASE}/reviews/", {"course": academic_setup["course"].pk, "rating": 3}, format="json")
    assert r.status_code == 403


# ------------------------------------------------------------------ reminders

def test_assignment_reminders_idempotent(academic_setup, student_a, other_student):
    a = academic_setup["assignment"]
    a.due_at = timezone.now() + datetime.timedelta(hours=5)
    a.save()
    AssignmentSubmission.objects.create(assignment=a, student=other_student, text_answer="done")
    assert send_due_reminders() == 1
    assert send_due_reminders() == 0
    assert Notification.objects.filter(recipient=student_a, kind="assignment_due").count() == 1
    assert not Notification.objects.filter(recipient=other_student, kind="assignment_due").exists()
    assert DueReminder.objects.count() == 1


def test_assignment_outside_window_not_reminded(academic_setup):
    # fixture assignment is due in 7 days
    assert send_due_reminders() == 0


def test_exam_reminders(academic_setup, student_a, other_student, inst_a):
    from exams.models import Exam, ExamAttempt

    exam = Exam.objects.create(
        institution=inst_a, course_offering=academic_setup["offering"], title="Final",
        status=Exam.STATUS_PUBLISHED, closes_at=timezone.now() + datetime.timedelta(hours=3),
    )
    Exam.objects.create(
        institution=inst_a, course_offering=academic_setup["offering"], title="Draft",
        status=Exam.STATUS_DRAFT, closes_at=timezone.now() + datetime.timedelta(hours=3),
    )
    ExamAttempt.objects.create(exam=exam, student=other_student, status=ExamAttempt.STATUS_SUBMITTED)
    assert send_due_reminders() == 1
    assert send_due_reminders() == 0
    n = Notification.objects.get(recipient=student_a, kind="exam_due")
    assert n.data["exam_id"] == exam.pk
