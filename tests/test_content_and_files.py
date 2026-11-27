"""Course content RBAC, CMS permissions and private file access."""
import datetime
from unittest import mock

import pytest

from courses.models import Module
from files.models import FileUpload
from news.models import News
from tests.conftest import make_user, results

pytestmark = pytest.mark.django_db


# ── course content ──────────────────────────────────────────────────────────

def test_is_staff_alone_grants_no_content_access(api, inst_a, academic_setup):
    staffer = make_user("staffer", None, inst_a, is_staff=True)
    resp = api(staffer).post("/api/courses/modules/", {
        "course": academic_setup["course"].pk, "title": "M1",
    }, format="json")
    assert resp.status_code == 403


def test_course_manager_confined_to_own_institution(api, admin_b, academic_setup):
    resp = api(admin_b).post("/api/courses/modules/", {
        "course": academic_setup["course"].pk, "title": "M1",
    }, format="json")
    assert resp.status_code == 403

    Module.objects.create(course=academic_setup["course"], title="Existing")
    assert results(api(admin_b).get("/api/courses/modules/")) == []


def test_course_manager_can_add_module_to_own_course(api, admin_a, academic_setup):
    resp = api(admin_a).post("/api/courses/modules/", {
        "course": academic_setup["course"].pk, "title": "M1",
    }, format="json")
    assert resp.status_code == 201, resp.content


def test_enrolled_student_reads_modules(api, student_a, academic_setup):
    Module.objects.create(course=academic_setup["course"], title="Intro")
    resp = api(student_a).get(f"/api/courses/modules/?course={academic_setup['course'].pk}")
    assert resp.status_code == 200
    assert len(results(resp)) == 1


# ── CMS ─────────────────────────────────────────────────────────────────────

def test_news_write_requires_content_manage(api, inst_a, admin_a, student_a):
    payload = {"title": "Eid", "category": "general", "date": str(datetime.date.today())}
    staffer = make_user("staffer", None, inst_a, is_staff=True)
    assert api(staffer).post("/api/news/", payload, format="json").status_code == 403
    assert api(student_a).post("/api/news/", payload, format="json").status_code == 403
    assert api(admin_a).post("/api/news/", payload, format="json").status_code == 201


def test_unpublished_news_hidden_from_public(api, admin_a):
    News.objects.create(title="Draft", category="g", date=datetime.date.today(), is_published=False)
    assert results(api().get("/api/news/")) == []
    assert len(results(api(admin_a).get("/api/news/"))) == 1


def test_form_responses_require_forms_view(api, inst_a, admin_a):
    staffer = make_user("staffer", None, inst_a, is_staff=True)
    assert api(staffer).get("/api/forms/khutba-registrations/").status_code == 403
    assert api(admin_a).get("/api/forms/khutba-registrations/").status_code == 200


# ── files ───────────────────────────────────────────────────────────────────

def _r2():
    r2 = mock.MagicMock()
    r2.generate_presigned_put.return_value = mock.Mock(upload_url="https://r2/put", key="k", expires_in=60)
    r2.generate_presigned_get.return_value = "https://r2/signed-get"
    return r2


def test_unenrolled_user_cannot_initiate_submission_upload(api, inst_a, academic_setup):
    outsider = make_user("outsider", "student", inst_a)
    with mock.patch("files.views.R2Service", return_value=_r2()):
        resp = api(outsider).post("/api/files/initiate-upload/", {
            "filename": "a.pdf", "content_type": "application/pdf", "size_bytes": 10,
            "used_for": "assignment_submission", "entity_id": academic_setup["assignment"].pk,
        }, format="json")
    assert resp.status_code == 403


def test_only_instructor_can_upload_instruction(api, student_a, instructor_a, academic_setup):
    payload = {
        "filename": "brief.pdf", "content_type": "application/pdf", "size_bytes": 10,
        "used_for": "assignment_instruction", "entity_id": academic_setup["offering"].pk,
    }
    with mock.patch("files.views.R2Service", return_value=_r2()):
        assert api(student_a).post("/api/files/initiate-upload/", payload, format="json").status_code == 403
        assert api(instructor_a).post("/api/files/initiate-upload/", payload, format="json").status_code == 201


def _submission_with_file(student, assignment):
    from academics.models import AssignmentSubmission
    f = FileUpload.objects.create(
        owner=student, original_filename="essay.pdf", storage_key="assignment_submissions/x.pdf",
        status=FileUpload.STATUS_UPLOADED, used_for="assignment_submission",
        entity_type="assignment_submission", entity_id=assignment.pk,
    )
    AssignmentSubmission.objects.create(assignment=assignment, student=student, attachment=f)
    return f


def test_submission_download_access(api, inst_a, student_a, other_student, instructor_a, admin_b, academic_setup):
    f = _submission_with_file(student_a, academic_setup["assignment"])
    url = f"/api/files/{f.pk}/download/"
    with mock.patch("files.views.R2Service", return_value=_r2()):
        owner = api(student_a).get(url)
        assert owner.status_code == 302 and owner["Location"] == "https://r2/signed-get"
        assert api(instructor_a).get(url).status_code == 302
        assert api(other_student).get(url).status_code == 404
        assert api(admin_b).get(url).status_code == 404
        assert api().get(url).status_code in (401, 403)


def test_submission_serializer_exposes_download_url_not_storage(api, student_a, academic_setup):
    _submission_with_file(student_a, academic_setup["assignment"])
    row = results(api(student_a).get("/api/academics/assignment-submissions/"))[0]
    assert "/api/files/" in row["attachment_details"]["url"]
    assert row["attachment_details"]["url"].endswith("/download/")


def test_student_cannot_manage_departments(api, student_a, admin_a):
    assert api(student_a).post("/api/institutions/departments/", {"name": "Hadith"}, format="json").status_code == 403
    assert api(student_a).get("/api/institutions/departments/").status_code == 403
    assert api(admin_a).get("/api/institutions/departments/").status_code == 200
