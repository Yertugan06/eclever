"""Phase 1 Teacher/Class/Student delivery routes (draft contract for review)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import ast
import base64
import binascii
import hashlib
import json
import os
import secrets
from typing import Annotated
from uuid import UUID
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from eclever.runner_client import RunnerBusy, RunnerUnavailable, evaluate_cases


app = FastAPI(title="EClever Phase 1 API", version="0.1.0")
COOKIE = "eclever_session"
HASHER = PasswordHasher()


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def origin() -> str:
    return os.environ.get("APP_ORIGIN", "http://localhost:5173")


def require_origin(request: Request) -> None:
    if request.headers.get("origin") != origin():
        raise HTTPException(403, "Origin not allowed")


def database():
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise RuntimeError("DATABASE_URL is required")
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        yield conn


Db = Annotated[psycopg.Connection, Depends(database)]


def user(request: Request, conn: Db) -> dict:
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Sign in required")
    row = conn.execute(
        "SELECT a.id, a.username, a.role, s.csrf_sha256 FROM identity.session s "
        "JOIN identity.account a ON a.id = s.account_id "
        "WHERE s.token_sha256 = %s AND s.expires_at > now()",
        (digest(token),),
    ).fetchone()
    if not row:
        raise HTTPException(401, "Session expired")
    return row


User = Annotated[dict, Depends(user)]


def write_user(request: Request, account: User, x_csrf_token: Annotated[str | None, Header()] = None) -> dict:
    require_origin(request)
    if not x_csrf_token or not secrets.compare_digest(digest(x_csrf_token), account["csrf_sha256"]):
        raise HTTPException(403, "CSRF token required")
    return account


WriteUser = Annotated[dict, Depends(write_user)]


def teacher(account: dict) -> None:
    if account["role"] != "teacher":
        raise HTTPException(403, "Teacher role required")


def student(account: dict) -> None:
    if account["role"] != "student":
        raise HTTPException(403, "Student role required")


class LoginBody(BaseModel):
    username: str
    password: str


@app.post("/auth/login")
def login(body: LoginBody, request: Request, response: Response, conn: Db):
    require_origin(request)
    account = conn.execute(
        "SELECT id, username, role, password_hash FROM identity.account WHERE username = %s",
        (body.username,),
    ).fetchone()
    try:
        if account is None or not HASHER.verify(account["password_hash"], body.password):
            raise HTTPException(401, "Invalid credentials")
    except VerificationError:
        raise HTTPException(401, "Invalid credentials") from None
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO identity.session (token_sha256, csrf_sha256, account_id, expires_at) "
        "VALUES (%s, %s, %s, %s)",
        (digest(token), digest(csrf), account["id"], datetime.now(timezone.utc) + timedelta(hours=12)),
    )
    response.set_cookie(
        COOKIE, token, httponly=True, secure=origin().startswith("https://"),
        samesite="strict", max_age=12 * 60 * 60, path="/",
    )
    return {"role": account["role"], "username": account["username"], "csrf_token": csrf}


@app.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, account: WriteUser, conn: Db):
    conn.execute("DELETE FROM identity.session WHERE token_sha256 = %s", (digest(request.cookies[COOKIE]),))
    response.delete_cookie(COOKIE, path="/")


class ClassBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)


@app.post("/classes", status_code=201)
def create_class(body: ClassBody, account: WriteUser, conn: Db):
    teacher(account)
    version = conn.execute(
        "SELECT id FROM content.version WHERE published_at IS NOT NULL "
        "ORDER BY published_at DESC, id DESC LIMIT 1"
    ).fetchone()
    if not version:
        raise HTTPException(409, "No published Content Version")
    row = conn.execute(
        "INSERT INTO identity.class (teacher_id, content_version_id, name) "
        "VALUES (%s, %s, %s) RETURNING id, content_version_id, name",
        (account["id"], version["id"], body.name.strip()),
    ).fetchone()
    return row


def own_class(conn: psycopg.Connection, class_id: UUID, teacher_id: UUID) -> dict:
    row = conn.execute(
        "SELECT id, name, content_version_id FROM identity.class "
        "WHERE id = %s AND teacher_id = %s",
        (class_id, teacher_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Class not found")
    return row


class RosterStudent(BaseModel):
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=16, max_length=200)


class RosterBody(BaseModel):
    client_key: UUID
    consent_confirmed: bool
    consent_statement: str = Field(min_length=1, max_length=500)
    students: list[RosterStudent] = Field(min_length=1, max_length=40)


@app.post("/classes/{class_id}/roster-batches", status_code=201)
def add_roster(class_id: UUID, body: RosterBody, account: WriteUser, conn: Db):
    teacher(account)
    own_class(conn, class_id, account["id"])
    if not body.consent_confirmed:
        raise HTTPException(422, "Consent Confirmation required")
    if any(not name.display_name.strip() for name in body.students):
        raise HTTPException(422, "Student display name required")
    payload = body.model_dump(mode="json")
    payload_hash = digest(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    with conn.transaction():
        inserted = conn.execute(
            "INSERT INTO identity.roster_batch (class_id, client_key, payload_sha256) "
            "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING client_key",
            (class_id, body.client_key, payload_hash),
        ).fetchone()
        if not inserted:
            prior = conn.execute(
                "SELECT payload_sha256, response FROM identity.roster_batch "
                "WHERE class_id = %s AND client_key = %s FOR UPDATE",
                (class_id, body.client_key),
            ).fetchone()
            if prior["payload_sha256"] != payload_hash or prior["response"] is None:
                raise HTTPException(409, "Roster client key reused with changed payload")
            return prior["response"]
        consent = conn.execute(
            "INSERT INTO identity.consent_confirmation (class_id, teacher_id, statement) "
            "VALUES (%s, %s, %s) RETURNING id",
            (class_id, account["id"], body.consent_statement.strip()),
        ).fetchone()
        cards = []
        for item in body.students:
            username = "student-" + secrets.token_hex(8)
            created = conn.execute(
                "INSERT INTO identity.account (username, password_hash, role) "
                "VALUES (%s, %s, 'student') RETURNING id",
                (username, HASHER.hash(item.password)),
            ).fetchone()
            conn.execute(
                "INSERT INTO identity.student "
                "(account_id, class_id, consent_confirmation_id, display_name) "
                "VALUES (%s, %s, %s, %s)",
                (created["id"], class_id, consent["id"], item.display_name.strip()),
            )
            cards.append({"username": username, "display_name": item.display_name.strip()})
        result = {"client_key": str(body.client_key), "students": cards}
        conn.execute(
            "UPDATE identity.roster_batch SET consent_confirmation_id = %s, response = %s "
            "WHERE class_id = %s AND client_key = %s",
            (consent["id"], Jsonb(result), class_id, body.client_key),
        )
        return result


@app.get("/classes/{class_id}/roster")
def class_roster(class_id: UUID, account: User, conn: Db):
    teacher(account)
    own_class(conn, class_id, account["id"])
    rows = conn.execute(
        "SELECT a.id, a.username, s.display_name, "
        "count(sub.check_id) FILTER (WHERE sub.submitted_at >= now() - interval '7 days') "
        "AS recent_submission_count, max(sub.submitted_at) AS latest_submission_at "
        "FROM identity.student s "
        "JOIN identity.account a ON a.id = s.account_id "
        "LEFT JOIN submissions.submission sub ON sub.student_id = s.account_id "
        "WHERE s.class_id = %s GROUP BY a.id, a.username, s.display_name "
        "ORDER BY s.display_name, a.username",
        (class_id,),
    ).fetchall()
    return {"students": rows}


@app.post("/classes/{class_id}/sections/{section_key}/open")
def open_section(class_id: UUID, section_key: str, account: WriteUser, conn: Db):
    teacher(account)
    own = own_class(conn, class_id, account["id"])
    exists = conn.execute(
        "SELECT 1 FROM content.section WHERE version_id = %s AND key = %s",
        (own["content_version_id"], section_key),
    ).fetchone()
    if not exists:
        raise HTTPException(404, "Section not found")
    conn.execute(
        "INSERT INTO identity.opened_section (class_id, content_version_id, section_key) "
        "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
        (class_id, own["content_version_id"], section_key),
    )
    return {"section_key": section_key, "content_version_id": own["content_version_id"]}


def own_student(conn: psycopg.Connection, student_id: UUID) -> dict:
    row = conn.execute(
        "SELECT s.class_id, c.content_version_id FROM identity.student s "
        "JOIN identity.class c ON c.id = s.class_id WHERE s.account_id = %s",
        (student_id,),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Student not found")
    return row


def eligible_skill(conn: psycopg.Connection, student_id: UUID, skill_key: str) -> dict:
    own = own_student(conn, student_id)
    row = conn.execute(
        "SELECT k.key, k.title_ru, k.section_key, k.version_id "
        "FROM content.skill k JOIN identity.opened_section o "
        "ON o.content_version_id = k.version_id AND o.section_key = k.section_key "
        "WHERE o.class_id = %s AND k.version_id = %s AND k.key = %s "
        "AND NOT EXISTS (SELECT 1 FROM content.prerequisite p "
        "WHERE p.version_id = k.version_id AND p.skill_key = k.key)",
        (own["class_id"], own["content_version_id"], skill_key),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Skill not available")
    return row


@app.get("/student/home")
def student_home(account: User, conn: Db):
    student(account)
    own = own_student(conn, account["id"])
    rows = conn.execute(
        "SELECT k.key, k.title_ru, k.section_key FROM content.skill k "
        "JOIN identity.opened_section o ON o.content_version_id = k.version_id "
        "AND o.section_key = k.section_key WHERE o.class_id = %s "
        "AND NOT EXISTS (SELECT 1 FROM content.prerequisite p "
        "WHERE p.version_id = k.version_id AND p.skill_key = k.key) "
        "ORDER BY k.section_key, k.key",
        (own["class_id"],),
    ).fetchall()
    return {"content_version_id": own["content_version_id"], "skills": rows}


@app.get("/student/skills/{skill_key}/worked-example")
def worked_example(skill_key: str, account: User, conn: Db):
    student(account)
    skill = eligible_skill(conn, account["id"], skill_key)
    example = conn.execute(
        "SELECT code, steps_ru FROM content.worked_example "
        "WHERE version_id = %s AND skill_key = %s",
        (skill["version_id"], skill_key),
    ).fetchone()
    return {"skill_key": skill_key, **example}


class ViewBody(BaseModel):
    action_id: UUID


@app.post("/student/skills/{skill_key}/worked-example/views")
def record_worked_example_view(skill_key: str, body: ViewBody, account: WriteUser, conn: Db):
    student(account)
    skill = eligible_skill(conn, account["id"], skill_key)
    own = own_student(conn, account["id"])
    payload = {"skill_key": skill_key}
    with conn.transaction():
        inserted = conn.execute(
            "INSERT INTO learning_analytics.event "
            "(student_id, class_id, content_version_id, event_type, action_id, payload) "
            "VALUES (%s, %s, %s, 'worked_example_viewed', %s, %s) "
            "ON CONFLICT DO NOTHING RETURNING id",
            (account["id"], own["class_id"], skill["version_id"], body.action_id, Jsonb(payload)),
        ).fetchone()
        if not inserted:
            prior = conn.execute(
                "SELECT event_type, payload FROM learning_analytics.event "
                "WHERE student_id = %s AND action_id = %s",
                (account["id"], body.action_id),
            ).fetchone()
            if prior["event_type"] != "worked_example_viewed" or prior["payload"] != payload:
                raise HTTPException(409, "Action ID reused with changed payload")
    return {"recorded": True, "action_id": body.action_id}


@app.get("/student/exercises/{exercise_key}")
def student_exercise(exercise_key: str, account: User, conn: Db):
    student(account)
    own = own_student(conn, account["id"])
    exercise = conn.execute(
        "SELECT e.key, e.kind, e.difficulty, e.prompt_ru, e.starter_code, e.skill_key, e.version_id "
        "FROM content.exercise e JOIN content.skill k ON k.version_id = e.version_id "
        "AND k.key = e.skill_key JOIN identity.opened_section o "
        "ON o.content_version_id = k.version_id AND o.section_key = k.section_key "
        "WHERE o.class_id = %s AND e.version_id = %s AND e.key = %s "
        "AND NOT EXISTS (SELECT 1 FROM content.prerequisite p "
        "WHERE p.version_id = k.version_id AND p.skill_key = k.key)",
        (own["class_id"], own["content_version_id"], exercise_key),
    ).fetchone()
    if not exercise:
        raise HTTPException(404, "Exercise not available")
    visible = conn.execute(
        "SELECT case_no, stdin, expected_output FROM content.test_case "
        "WHERE version_id = %s AND exercise_key = %s AND visible = true ORDER BY case_no",
        (exercise["version_id"], exercise_key),
    ).fetchall()
    return {**exercise, "visible_test_cases": visible}


def own_context(conn: psycopg.Connection, context_id: UUID, student_id: UUID) -> dict:
    row = conn.execute(
        "SELECT c.id, c.class_id, c.content_version_id, c.exercise_key, c.kind, "
        "c.opened_at, c.expires_at, e.kind AS exercise_kind, e.expected_output "
        "FROM submissions.exercise_context c JOIN content.exercise e "
        "ON e.version_id = c.content_version_id AND e.key = c.exercise_key "
        "WHERE c.id = %s AND c.student_id = %s",
        (context_id, student_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Exercise Context not found")
    return row


@app.post("/student/exercises/{exercise_key}/contexts")
def open_context(exercise_key: str, account: WriteUser, conn: Db):
    student(account)
    exercise = student_exercise(exercise_key, account, conn)
    own = own_student(conn, account["id"])
    existing = conn.execute(
        "SELECT id, opened_at, expires_at FROM submissions.exercise_context "
        "WHERE student_id = %s AND content_version_id = %s AND exercise_key = %s "
        "AND kind = 'ordinary' AND expires_at > now() "
        "ORDER BY opened_at DESC LIMIT 1",
        (account["id"], own["content_version_id"], exercise_key),
    ).fetchone()
    if existing:
        return {"id": existing["id"], "exercise_key": exercise_key,
                "opened_at": existing["opened_at"], "expires_at": existing["expires_at"]}
    row = conn.execute(
        "INSERT INTO submissions.exercise_context "
        "(student_id, class_id, content_version_id, exercise_key, kind, expires_at) "
        "VALUES (%s, %s, %s, %s, 'ordinary', now() + interval '14 days') "
        "RETURNING id, opened_at, expires_at",
        (account["id"], own["class_id"], exercise["version_id"], exercise_key),
    ).fetchone()
    return {"id": row["id"], "exercise_key": exercise_key,
            "opened_at": row["opened_at"], "expires_at": row["expires_at"]}


@app.get("/student/contexts/{context_id}")
def read_context(context_id: UUID, account: User, conn: Db):
    student(account)
    context = own_context(conn, context_id, account["id"])
    if context["expires_at"] <= datetime.now(timezone.utc):
        raise HTTPException(410, "Exercise Context expired")
    return {key: context[key] for key in
            ("id", "exercise_key", "kind", "opened_at", "expires_at", "content_version_id")}


class PredictionBody(BaseModel):
    action_id: UUID
    answer: str = Field(max_length=65536)


def comparable_output(value: str) -> str:
    return value.replace("\r\n", "\n").rstrip("\n")


@app.post("/student/contexts/{context_id}/prediction-checks")
def check_prediction(context_id: UUID, body: PredictionBody, account: WriteUser, conn: Db):
    student(account)
    prior = conn.execute(
        "SELECT context_id, answer, response FROM submissions.prediction_check "
        "WHERE student_id = %s AND action_id = %s",
        (account["id"], body.action_id),
    ).fetchone()
    if prior:
        if prior["context_id"] == context_id and prior["answer"] == body.answer:
            return prior["response"]
        raise HTTPException(409, "Action ID reused with changed payload")
    context = own_context(conn, context_id, account["id"])
    if context["exercise_kind"] != "predict":
        raise HTTPException(409, "Prediction requires a Predict Exercise")
    if context["expires_at"] <= datetime.now(timezone.utc):
        raise HTTPException(410, "Exercise Context expired")
    actual = context["expected_output"]
    correct = comparable_output(body.answer) == comparable_output(actual)
    result = {
        "context_id": str(context_id), "action_id": str(body.action_id),
        "correct": correct, "actual_output": actual,
        "feedback_ru": "Верно! Вывод совпадает." if correct else "Пока не совпало. Сравни свой ответ с выводом программы.",
    }
    with conn.transaction():
        inserted = conn.execute(
            "INSERT INTO submissions.prediction_check "
            "(student_id, action_id, context_id, answer, correct, actual_output, response) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING action_id",
            (account["id"], body.action_id, context_id, body.answer, correct, actual, Jsonb(result)),
        ).fetchone()
        if not inserted:
            other = conn.execute(
                "SELECT context_id, answer, response FROM submissions.prediction_check "
                "WHERE student_id = %s AND action_id = %s",
                (account["id"], body.action_id),
            ).fetchone()
            if other["context_id"] == context_id and other["answer"] == body.answer:
                return other["response"]
            raise HTTPException(409, "Action ID reused with changed payload")
        event = conn.execute(
            "INSERT INTO learning_analytics.event "
            "(student_id, class_id, content_version_id, event_type, action_id, payload) "
            "VALUES (%s, %s, %s, 'prediction_checked', %s, %s) "
            "ON CONFLICT DO NOTHING RETURNING id",
            (account["id"], context["class_id"], context["content_version_id"],
             body.action_id, Jsonb({"context_id": str(context_id), "correct": correct})),
        ).fetchone()
        if not event:
            raise HTTPException(409, "Action ID already used for another action")
    return result


class CodeBody(BaseModel):
    action_id: UUID
    code: str = Field(max_length=65536)
    active_seconds: int = Field(ge=0, le=3600)


def normalized_code_sha256(code: str) -> str:
    try:
        normalized = ast.dump(ast.parse(code), include_attributes=False)
    except SyntaxError:
        normalized = code.replace("\r\n", "\n").strip()
    return digest(normalized)


def code_check(context_id: UUID, body: CodeBody, account: dict,
               conn: psycopg.Connection, kind: str) -> dict:
    student(account)
    request_hash = digest(json.dumps(
        {"context_id": str(context_id), "kind": kind, **body.model_dump(mode="json")},
        sort_keys=True, separators=(",", ":"),
    ))
    prior = conn.execute(
        "SELECT request_sha256, response FROM submissions.code_check "
        "WHERE student_id = %s AND action_id = %s",
        (account["id"], body.action_id),
    ).fetchone()
    if prior:
        if prior["request_sha256"] == request_hash:
            return prior["response"]
        raise HTTPException(409, "Action ID reused with changed payload")
    used = conn.execute(
        "SELECT 1 FROM learning_analytics.event WHERE student_id = %s AND action_id = %s",
        (account["id"], body.action_id),
    ).fetchone()
    if used:
        raise HTTPException(409, "Action ID already used")
    context = own_context(conn, context_id, account["id"])
    if context["exercise_kind"] == "predict" or context["kind"] != "ordinary":
        raise HTTPException(409, "Code check requires an ordinary code Exercise")
    if context["expires_at"] <= datetime.now(timezone.utc):
        raise HTTPException(410, "Exercise Context expired")
    cases = conn.execute(
        "SELECT case_no, visible, stdin, expected_output FROM content.test_case "
        "WHERE version_id = %s AND exercise_key = %s "
        + ("AND visible = true " if kind == "run" else "") + "ORDER BY case_no",
        (context["content_version_id"], context["exercise_key"]),
    ).fetchall()
    if not cases:
        raise HTTPException(409, "Exercise has no eligible Test Cases")
    try:
        outcomes = evaluate_cases(body.code, cases)
    except RunnerBusy:
        raise HTTPException(503, "runner_busy") from None
    except RunnerUnavailable:
        raise HTTPException(503, "runner_unavailable") from None
    visible = [
        {"case_no": case["case_no"], "stdin": case["stdin"],
         "expected_output": case["expected_output"], "actual_output": case["actual_output"],
         "passed": case["passed"]}
        for case in outcomes if case["visible"]
    ]
    hidden_failures = sum(not case["passed"] for case in outcomes if not case["visible"])
    failure = next((case for case in outcomes if case["visible"] and not case["passed"]), None)
    passed = all(case["passed"] for case in outcomes)
    check_id = uuid4()
    code_hash = normalized_code_sha256(body.code)
    with conn.transaction():
        conn.execute("SELECT id FROM submissions.exercise_context WHERE id = %s FOR UPDATE", (context_id,))
        duplicate_of = None
        if kind == "submit":
            duplicate = conn.execute(
                "SELECT check_id FROM submissions.submission "
                "WHERE context_id = %s AND normalized_code_sha256 = %s "
                "AND duplicate_of IS NULL ORDER BY submitted_at LIMIT 1 FOR UPDATE",
                (context_id, code_hash),
            ).fetchone()
            duplicate_of = duplicate["check_id"] if duplicate else None
        result = {
            "check_id": str(check_id), "context_id": str(context_id), "kind": kind,
            "passed": passed, "visible_cases": visible,
            "hidden_failure_count": hidden_failures,
            "error_text": failure["error_text"] if failure else "",
            "explanation_ru": (failure["explanation_ru"] if failure else
                               "Не все скрытые проверки пройдены. Проверь особые случаи."
                               if hidden_failures else "Все проверки пройдены."),
            "duplicate": duplicate_of is not None if kind == "submit" else None,
            "active_seconds": body.active_seconds,
        }
        inserted = conn.execute(
            "INSERT INTO submissions.code_check "
            "(id, student_id, context_id, action_id, kind, code, normalized_code_sha256, "
            "request_sha256, active_seconds, passed, response) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING RETURNING id",
            (check_id, account["id"], context_id, body.action_id, kind, body.code,
             code_hash, request_hash, body.active_seconds, passed, Jsonb(result)),
        ).fetchone()
        if not inserted:
            other = conn.execute(
                "SELECT request_sha256, response FROM submissions.code_check "
                "WHERE student_id = %s AND action_id = %s",
                (account["id"], body.action_id),
            ).fetchone()
            if other and other["request_sha256"] == request_hash:
                return other["response"]
            raise HTTPException(409, "Action ID reused with changed payload")
        if kind == "submit":
            conn.execute(
                "INSERT INTO submissions.submission "
                "(check_id, student_id, context_id, normalized_code_sha256, duplicate_of) "
                "VALUES (%s, %s, %s, %s, %s)",
                (check_id, account["id"], context_id, code_hash, duplicate_of),
            )
            if duplicate_of is None:
                skill = conn.execute(
                    "SELECT skill_key FROM content.exercise WHERE version_id = %s AND key = %s",
                    (context["content_version_id"], context["exercise_key"]),
                ).fetchone()["skill_key"]
                conn.execute(
                    "INSERT INTO knowledge.observation "
                    "(submission_check_id, student_id, content_version_id, primary_skill_key) "
                    "VALUES (%s, %s, %s, %s)",
                    (check_id, account["id"], context["content_version_id"], skill),
                )
        event = conn.execute(
            "INSERT INTO learning_analytics.event "
            "(student_id, class_id, content_version_id, event_type, action_id, payload) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
            (account["id"], context["class_id"], context["content_version_id"],
             "run_completed" if kind == "run" else "submission_completed", body.action_id,
             Jsonb({"check_id": str(check_id), "passed": passed,
                    "duplicate": duplicate_of is not None if kind == "submit" else None})),
        ).fetchone()
        if not event:
            raise HTTPException(409, "Action ID already used")
    return result


@app.post("/student/contexts/{context_id}/runs")
def run_code(context_id: UUID, body: CodeBody, account: WriteUser, conn: Db):
    return code_check(context_id, body, account, conn, "run")


@app.post("/student/contexts/{context_id}/submissions")
def submit_code(context_id: UUID, body: CodeBody, account: WriteUser, conn: Db):
    return code_check(context_id, body, account, conn, "submit")


def encode_submission_cursor(submitted_at: datetime, check_id: UUID) -> str:
    raw = json.dumps({"at": submitted_at.isoformat(), "id": str(check_id)}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_submission_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        value = json.loads(raw)
        at = datetime.fromisoformat(value["at"])
        if at.tzinfo is None:
            raise ValueError("cursor time needs a timezone")
        return at, UUID(value["id"])
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, binascii.Error):
        raise HTTPException(422, "Invalid pagination cursor") from None


@app.get("/classes/{class_id}/students/{student_id}/submissions")
def teacher_submissions(class_id: UUID, student_id: UUID, account: User, conn: Db,
                        limit: int = Query(default=20, ge=1, le=50), cursor: str | None = None):
    teacher(account)
    own_class(conn, class_id, account["id"])
    belongs = conn.execute(
        "SELECT 1 FROM identity.student WHERE account_id = %s AND class_id = %s",
        (student_id, class_id),
    ).fetchone()
    if not belongs:
        raise HTTPException(404, "Student not found in Class")
    params: list = [student_id, class_id]
    statement = (
        "SELECT s.check_id, s.context_id, s.submitted_at, s.duplicate_of, "
        "c.code, c.passed, c.response, x.exercise_key, x.content_version_id "
        "FROM submissions.submission s JOIN submissions.code_check c ON c.id = s.check_id "
        "JOIN submissions.exercise_context x ON x.id = s.context_id "
        "WHERE s.student_id = %s AND x.class_id = %s "
    )
    if cursor:
        at, check_id = decode_submission_cursor(cursor)
        statement += "AND (s.submitted_at, s.check_id) < (%s, %s) "
        params.extend((at, check_id))
    statement += "ORDER BY s.submitted_at DESC, s.check_id DESC LIMIT %s"
    params.append(limit + 1)
    rows = conn.execute(statement, params).fetchall()
    page = rows[:limit]
    items = []
    for row in page:
        visible = row["response"]["visible_cases"]
        items.append({
            "check_id": row["check_id"], "context_id": row["context_id"],
            "exercise_key": row["exercise_key"], "content_version_id": row["content_version_id"],
            "submitted_at": row["submitted_at"], "code": row["code"],
            "passed": row["passed"], "duplicate": row["duplicate_of"] is not None,
            "visible_case_count": len(visible),
            "visible_passed_count": sum(bool(case["passed"]) for case in visible),
            "hidden_failure_count": row["response"]["hidden_failure_count"],
        })
    next_cursor = None
    if len(rows) > limit and page:
        next_cursor = encode_submission_cursor(page[-1]["submitted_at"], page[-1]["check_id"])
    return {"submissions": items, "next_cursor": next_cursor}
