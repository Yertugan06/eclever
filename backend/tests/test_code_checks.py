from uuid import uuid4

import psycopg

from eclever import api
from eclever.runner_client import RunnerBusy
from test_api_phase1 import setup, signed_in_client


def ready_student(setup):
    dsn, teacher_name, teacher_password, _ = setup
    teacher, teacher_headers = signed_in_client(teacher_name, teacher_password)
    class_id = teacher.post("/classes", json={"name": "Code"}, headers=teacher_headers).json()["id"]
    password = "strong-password-for-code-test"
    batch = {"client_key": str(uuid4()), "consent_confirmed": True,
             "consent_statement": "External consent confirmed",
             "students": [{"display_name": "Student Code", "password": password}]}
    username = teacher.post(f"/classes/{class_id}/roster-batches", json=batch,
                            headers=teacher_headers).json()["students"][0]["username"]
    teacher.post(f"/classes/{class_id}/sections/python-output/open", headers=teacher_headers)
    learner, headers = signed_in_client(username, password)
    context_id = learner.post("/student/exercises/write-echo/contexts", headers=headers).json()["id"]
    return dsn, learner, headers, context_id


def fake_cases(code, cases):
    outcomes = []
    for case in cases:
        hidden_bad = code == "hidden-fail" and not case["visible"]
        passed = code != "bad" and not hidden_bad
        outcomes.append({"case_no": case["case_no"], "visible": case["visible"],
                         "stdin": case["stdin"], "expected_output": case["expected_output"],
                         "actual_output": case["expected_output"] if passed else "wrong\n",
                         "passed": passed,
                         "error_text": "SECRET hidden input Python" if hidden_bad else "",
                         "explanation_ru": "Проверь вывод.", "reason": "ok"})
    return outcomes


def counts(dsn):
    with psycopg.connect(dsn) as conn:
        return tuple(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in (
            "submissions.code_check", "submissions.submission", "knowledge.observation",
            "learning_analytics.event"))


def test_run_submit_duplicate_retry_and_hidden_filter(setup, monkeypatch):
    dsn, learner, headers, context_id = ready_student(setup)
    monkeypatch.setattr(api, "evaluate_cases", fake_cases)
    before = counts(dsn)
    run_url = f"/student/contexts/{context_id}/runs"
    submit_url = f"/student/contexts/{context_id}/submissions"
    run_body = {"action_id": str(uuid4()), "code": "print(input())", "active_seconds": 12}
    run = learner.post(run_url, json=run_body, headers=headers)
    assert run.status_code == 200, run.text
    assert run.json()["hidden_failure_count"] == 0
    assert len(run.json()["visible_cases"]) == 1
    after_run = counts(dsn)
    assert after_run[0] == before[0] + 1
    assert after_run[1] == before[1]
    assert after_run[2] == before[2]
    assert after_run[3] == before[3] + 1
    assert learner.post(run_url, json=run_body, headers=headers).json() == run.json()
    assert learner.post(run_url, json={**run_body, "code": "bad"},
                        headers=headers).status_code == 409

    submit_body = {"action_id": str(uuid4()), "code": "print(input())", "active_seconds": 20}
    first = learner.post(submit_url, json=submit_body, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["duplicate"] is False
    assert learner.post(submit_url, json=submit_body, headers=headers).json() == first.json()
    assert counts(dsn)[2] == before[2] + 1
    same_code = learner.post(submit_url, json={"action_id": str(uuid4()),
                                                  "code": "print( input() )\n# comment",
                                                  "active_seconds": 4}, headers=headers)
    assert same_code.json()["duplicate"] is True
    assert counts(dsn)[2] == before[2] + 1
    hidden = learner.post(submit_url, json={"action_id": str(uuid4()),
                                               "code": "hidden-fail", "active_seconds": 5},
                          headers=headers)
    assert hidden.json()["hidden_failure_count"] == 1
    assert hidden.json()["visible_cases"][0]["passed"] is True
    assert "SECRET" not in hidden.text and "Python" not in hidden.text
    assert "expected_output" not in hidden.text.split("hidden_failure_count", 1)[1]
    assert counts(dsn)[2] == before[2] + 2


def test_runner_busy_does_not_consume_action_or_evidence(setup, monkeypatch):
    dsn, learner, headers, context_id = ready_student(setup)
    before = counts(dsn)
    def busy(code, cases):
        raise RunnerBusy()
    monkeypatch.setattr(api, "evaluate_cases", busy)
    url = f"/student/contexts/{context_id}/submissions"
    body = {"action_id": str(uuid4()), "code": "print(input())", "active_seconds": 3}
    response = learner.post(url, json=body, headers=headers)
    assert response.status_code == 503 and response.json()["detail"] == "runner_busy"
    assert counts(dsn) == before
    monkeypatch.setattr(api, "evaluate_cases", fake_cases)
    assert learner.post(url, json=body, headers=headers).status_code == 200


def test_failed_run_has_no_observation_and_expired_context_can_be_replaced(setup, monkeypatch):
    dsn, learner, headers, context_id = ready_student(setup)
    monkeypatch.setattr(api, "evaluate_cases", fake_cases)
    before = counts(dsn)
    failed = learner.post(f"/student/contexts/{context_id}/runs",
                          json={"action_id": str(uuid4()), "code": "bad", "active_seconds": 6},
                          headers=headers)
    assert failed.status_code == 200 and failed.json()["passed"] is False
    assert failed.json()["visible_cases"][0]["passed"] is False
    assert counts(dsn)[2] == before[2]
    with psycopg.connect(dsn) as conn:
        conn.execute(
            "UPDATE submissions.exercise_context SET opened_at = now() - interval '30 days', "
            "expires_at = now() - interval '16 days' WHERE id = %s", (context_id,),
        )
    submit_url = f"/student/contexts/{context_id}/submissions"
    assert learner.post(submit_url, json={"action_id": str(uuid4()), "code": "print(input())",
                                          "active_seconds": 1}, headers=headers).status_code == 410
    fresh_id = learner.post("/student/exercises/write-echo/contexts", headers=headers).json()["id"]
    assert fresh_id != context_id
    assert learner.post(f"/student/contexts/{fresh_id}/submissions",
                        json={"action_id": str(uuid4()), "code": "print(input())",
                              "active_seconds": 1}, headers=headers).status_code == 200
    assert counts(dsn)[2] == before[2] + 1
