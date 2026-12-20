from uuid import uuid4

import psycopg

from eclever import api
from eclever.admin import create_teacher
from test_api_phase1 import setup, signed_in_client
from test_code_checks import fake_cases


def test_teacher_reads_paged_stored_submissions_without_hidden_cases(setup, monkeypatch):
    dsn, teacher_name, teacher_password, version_id = setup
    teacher, teacher_headers = signed_in_client(teacher_name, teacher_password)
    class_id = teacher.post("/classes", json={"name": "Teacher view"},
                            headers=teacher_headers).json()["id"]
    password = "strong-password-for-teacher-view"
    batch = {"client_key": str(uuid4()), "consent_confirmed": True,
             "consent_statement": "External consent confirmed",
             "students": [{"display_name": "Student View", "password": password}]}
    card = teacher.post(f"/classes/{class_id}/roster-batches", json=batch,
                        headers=teacher_headers).json()["students"][0]
    student_id = teacher.get(f"/classes/{class_id}/roster").json()["students"][0]["id"]
    teacher.post(f"/classes/{class_id}/sections/python-output/open", headers=teacher_headers)
    learner, learner_headers = signed_in_client(card["username"], password)
    context_id = learner.post("/student/exercises/write-echo/contexts",
                              headers=learner_headers).json()["id"]
    monkeypatch.setattr(api, "evaluate_cases", fake_cases)
    for code in ("print(input())", "print( input() )\n# duplicate", "hidden-fail"):
        result = learner.post(f"/student/contexts/{context_id}/submissions",
                              json={"action_id": str(uuid4()), "code": code,
                                    "active_seconds": 4}, headers=learner_headers)
        assert result.status_code == 200, result.text
    roster = teacher.get(f"/classes/{class_id}/roster").json()["students"][0]
    assert roster["recent_submission_count"] == 3
    assert roster["latest_submission_at"] is not None
    url = f"/classes/{class_id}/students/{student_id}/submissions"
    with psycopg.connect(dsn) as conn:
        before_events = conn.execute("SELECT count(*) FROM learning_analytics.event").fetchone()[0]
    page1 = teacher.get(url, params={"limit": 2})
    assert page1.status_code == 200, page1.text
    assert len(page1.json()["submissions"]) == 2
    assert page1.json()["next_cursor"]
    page2 = teacher.get(url, params={"limit": 2, "cursor": page1.json()["next_cursor"]})
    assert len(page2.json()["submissions"]) == 1
    assert page2.json()["next_cursor"] is None
    ids = [item["check_id"] for item in page1.json()["submissions"] + page2.json()["submissions"]]
    assert len(set(ids)) == 3
    for item in page1.json()["submissions"] + page2.json()["submissions"]:
        assert item["context_id"] == context_id
        assert item["exercise_key"] == "write-echo"
        assert item["content_version_id"] == version_id
        assert "code" in item and "passed" in item
        assert item["visible_case_count"] == 1
        assert "visible_cases" not in item and "expected_output" not in item
    assert "Python" not in page1.text
    assert teacher.get(url, params={"cursor": "invalid!"}).status_code == 422
    assert teacher.post(url, json={"grade": 5}, headers=teacher_headers).status_code == 405
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM learning_analytics.event").fetchone()[0] == before_events
    assert learner.get(url).status_code == 403

    with psycopg.connect(dsn) as conn:
        other_name = "teacher-" + uuid4().hex[:12]
        other_password = create_teacher(conn, other_name)
    other, _ = signed_in_client(other_name, other_password)
    assert other.get(url).status_code == 404
