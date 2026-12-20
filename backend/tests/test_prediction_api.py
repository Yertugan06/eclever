from uuid import uuid4

import psycopg

from test_api_phase1 import setup, signed_in_client


def test_prediction_is_formative_idempotent_and_student_private(setup):
    dsn, teacher_name, teacher_password, _ = setup
    teacher, teacher_headers = signed_in_client(teacher_name, teacher_password)
    class_id = teacher.post("/classes", json={"name": "Predict"}, headers=teacher_headers).json()["id"]
    passwords = ["strong-password-for-student-1", "strong-password-for-student-2"]
    batch = {"client_key": str(uuid4()), "consent_confirmed": True,
             "consent_statement": "External consent confirmed",
             "students": [{"display_name": "Student A", "password": passwords[0]},
                          {"display_name": "Student B", "password": passwords[1]}]}
    roster = teacher.post(f"/classes/{class_id}/roster-batches", json=batch,
                          headers=teacher_headers).json()["students"]
    first, first_headers = signed_in_client(roster[0]["username"], passwords[0])
    second, second_headers = signed_in_client(roster[1]["username"], passwords[1])
    url = "/student/exercises/predict-greeting/contexts"
    assert first.post(url, headers=first_headers).status_code == 404
    teacher.post(f"/classes/{class_id}/sections/python-output/open", headers=teacher_headers)
    with psycopg.connect(dsn) as conn:
        before_events = conn.execute("SELECT count(*) FROM learning_analytics.event").fetchone()[0]
    opened = first.post(url, headers=first_headers)
    assert opened.status_code == 200, opened.text
    context_id = opened.json()["id"]
    assert first.post(url, headers=first_headers).json()["id"] == context_id
    assert first.get(f"/student/contexts/{context_id}").status_code == 200
    assert second.get(f"/student/contexts/{context_id}").status_code == 404
    assert second.post(f"/student/contexts/{context_id}/prediction-checks",
                       json={"action_id": str(uuid4()), "answer": "Привет!"},
                       headers=second_headers).status_code == 404
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM learning_analytics.event").fetchone()[0] == before_events

    check_url = f"/student/contexts/{context_id}/prediction-checks"
    action = str(uuid4())
    body = {"action_id": action, "answer": "Привет!"}
    result = first.post(check_url, json=body, headers=first_headers)
    assert result.status_code == 200, result.text
    assert result.json()["correct"] is True
    assert result.json()["actual_output"] == "Привет!\n"
    assert first.post(check_url, json=body, headers=first_headers).json() == result.json()
    assert first.post(check_url, json={**body, "answer": "неверно"},
                      headers=first_headers).status_code == 409
    wrong = first.post(check_url, json={"action_id": str(uuid4()), "answer": "неверно"},
                       headers=first_headers)
    assert wrong.json()["correct"] is False
    with psycopg.connect(dsn) as conn:
        assert conn.execute(
            "SELECT count(*) FROM learning_analytics.event WHERE event_type = 'prediction_checked'"
        ).fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM learning_analytics.event").fetchone()[0] == before_events + 2


def test_context_expiry_uses_server_time_and_wrong_type_is_rejected(setup):
    dsn, teacher_name, teacher_password, _ = setup
    teacher, teacher_headers = signed_in_client(teacher_name, teacher_password)
    class_id = teacher.post("/classes", json={"name": "Expiry"}, headers=teacher_headers).json()["id"]
    password = "strong-password-for-context-test"
    batch = {"client_key": str(uuid4()), "consent_confirmed": True,
             "consent_statement": "External consent confirmed",
             "students": [{"display_name": "Student C", "password": password}]}
    username = teacher.post(f"/classes/{class_id}/roster-batches", json=batch,
                            headers=teacher_headers).json()["students"][0]["username"]
    teacher.post(f"/classes/{class_id}/sections/python-output/open", headers=teacher_headers)
    learner, headers = signed_in_client(username, password)
    code_id = learner.post("/student/exercises/write-echo/contexts", headers=headers).json()["id"]
    assert learner.post(f"/student/contexts/{code_id}/prediction-checks",
                        json={"action_id": str(uuid4()), "answer": "x"},
                        headers=headers).status_code == 409
    context_id = learner.post("/student/exercises/predict-greeting/contexts",
                              headers=headers).json()["id"]
    with psycopg.connect(dsn) as conn:
        conn.execute(
            "UPDATE submissions.exercise_context SET opened_at = now() - interval '30 days', "
            "expires_at = now() - interval '16 days' WHERE id = %s", (context_id,),
        )
    assert learner.get(f"/student/contexts/{context_id}").status_code == 410
    assert learner.post(f"/student/contexts/{context_id}/prediction-checks",
                        json={"action_id": str(uuid4()), "answer": "Привет!"},
                        headers=headers).status_code == 410
