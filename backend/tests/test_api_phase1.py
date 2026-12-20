import json
import os
from pathlib import Path
import secrets
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
import pytest

from eclever.admin import create_teacher, migrate, publish
from eclever.api import app


FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "phase1-starter.json"
ORIGIN = "http://localhost:5173"


@pytest.fixture
def setup(monkeypatch):
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL is needed")
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("APP_ORIGIN", ORIGIN)
    with psycopg.connect(dsn) as conn:
        migrate(conn)
        teacher_name = "teacher-" + uuid4().hex[:12]
        teacher_password = create_teacher(conn, teacher_name)
        manifest = json.loads(FIXTURE.read_text(encoding="utf-8"))
        manifest["manifest_version"] = "api-test-" + uuid4().hex[:12]
        version_id = publish(conn, manifest, "a" * 40, 1)
        conn.commit()
    return dsn, teacher_name, teacher_password, version_id


def signed_in_client(username, password):
    client = TestClient(app)
    response = client.post("/auth/login", json={"username": username, "password": password},
                           headers={"Origin": ORIGIN})
    assert response.status_code == 200, response.text
    csrf = response.json()["csrf_token"]
    return client, {"Origin": ORIGIN, "X-CSRF-Token": csrf}


def test_teacher_to_student_roster_and_reads_are_isolated(setup):
    dsn, teacher_name, teacher_password, version_id = setup
    teacher, headers = signed_in_client(teacher_name, teacher_password)
    assert teacher.post("/classes", json={"name": "Demo"}).status_code == 403
    created = teacher.post("/classes", json={"name": "Demo"}, headers=headers)
    assert created.status_code == 201, created.text
    class_id = created.json()["id"]
    assert created.json()["content_version_id"] == version_id
    student_password = secrets.token_urlsafe(24)
    roster = {"client_key": str(uuid4()), "consent_confirmed": True,
              "consent_statement": "External guardian consent confirmed",
              "students": [{"display_name": "Ира К.", "password": student_password}]}
    denied = teacher.post(f"/classes/{class_id}/roster-batches",
                          json={**roster, "consent_confirmed": False}, headers=headers)
    assert denied.status_code == 422
    first = teacher.post(f"/classes/{class_id}/roster-batches", json=roster, headers=headers)
    assert first.status_code == 201, first.text
    assert "password" not in first.text
    retry = teacher.post(f"/classes/{class_id}/roster-batches", json=roster, headers=headers)
    assert retry.json() == first.json()
    changed = {**roster, "students": [{"display_name": "Ира К.", "password": secrets.token_urlsafe(24)}]}
    assert teacher.post(f"/classes/{class_id}/roster-batches", json=changed, headers=headers).status_code == 409
    assert len(teacher.get(f"/classes/{class_id}/roster").json()["students"]) == 1

    username = first.json()["students"][0]["username"]
    learner, learner_headers = signed_in_client(username, student_password)
    assert learner.get("/student/home").json()["skills"] == []
    assert teacher.post(f"/classes/{class_id}/sections/python-output/open", headers=headers).status_code == 200
    assert learner.get("/student/home").json()["skills"][0]["key"] == "print-text"
    exercise = learner.get("/student/exercises/write-echo").json()
    assert exercise["visible_test_cases"] == [{"case_no": 1, "stdin": "кот\n", "expected_output": "кот\n"}]
    assert "reference_solution" not in exercise
    assert "Python" not in json.dumps(exercise, ensure_ascii=False)
    assert "expected_output" not in learner.get("/student/exercises/predict-greeting").json()

    with psycopg.connect(dsn) as conn:
        before = conn.execute("SELECT count(*) FROM learning_analytics.event").fetchone()[0]
    assert learner.get("/student/skills/print-text/worked-example").status_code == 200
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM learning_analytics.event").fetchone()[0] == before
    action = str(uuid4())
    url = "/student/skills/print-text/worked-example/views"
    assert learner.post(url, json={"action_id": action}, headers=learner_headers).status_code == 200
    assert learner.post(url, json={"action_id": action}, headers=learner_headers).status_code == 200
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM learning_analytics.event").fetchone()[0] == before + 1
    assert learner.get(f"/classes/{class_id}/roster").status_code == 403

    with psycopg.connect(dsn) as conn:
        other_name = "teacher-" + uuid4().hex[:12]
        other_password = create_teacher(conn, other_name)
    other, other_headers = signed_in_client(other_name, other_password)
    assert other.get(f"/classes/{class_id}/roster").status_code == 404
    assert other.post(f"/classes/{class_id}/sections/python-output/open",
                      headers=other_headers).status_code == 404


def test_class_remains_pinned_to_published_version(setup):
    dsn, teacher_name, teacher_password, version_id = setup
    teacher, headers = signed_in_client(teacher_name, teacher_password)
    class_id = teacher.post("/classes", json={"name": "Pinned"}, headers=headers).json()["id"]
    manifest = json.loads(FIXTURE.read_text(encoding="utf-8"))
    manifest["manifest_version"] = "later-" + uuid4().hex[:12]
    manifest["sections"][0]["title_ru"] = "Later title"
    with psycopg.connect(dsn) as conn:
        later = publish(conn, manifest, "b" * 40, 2)
    assert later > version_id
    assert teacher.post(f"/classes/{class_id}/sections/python-output/open", headers=headers).json()["content_version_id"] == version_id
