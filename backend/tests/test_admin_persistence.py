import json
import os
from pathlib import Path
import uuid

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
import psycopg
import pytest

from eclever.admin import create_teacher, main, migrate, publish, reset_student


FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "phase1-starter.json"


@pytest.fixture
def conn():
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL is needed for PostgreSQL persistence checks")
    with psycopg.connect(dsn) as connection:
        migrate(connection)
        yield connection


def test_publish_is_atomic_and_immutable(conn):
    manifest = json.loads(FIXTURE.read_text(encoding="utf-8"))
    before = conn.execute("SELECT count(*) FROM content.version").fetchone()[0]
    version_id = publish(conn, manifest, "a" * 40, 1)
    assert conn.execute(
        "SELECT published_at IS NOT NULL FROM content.version WHERE id = %s", (version_id,)
    ).fetchone()[0]
    assert conn.execute(
        "SELECT count(*) FROM content.exercise WHERE version_id = %s", (version_id,)
    ).fetchone()[0] == 2
    assert conn.execute("SELECT count(*) FROM content.version").fetchone()[0] == before + 1
    original = conn.execute(
        "SELECT manifest FROM content.version WHERE id = %s", (version_id,)
    ).fetchone()[0]
    later_manifest = json.loads(FIXTURE.read_text(encoding="utf-8"))
    later_manifest["manifest_version"] = "phase1-starter-2026-12-21"
    later_manifest["sections"][0]["title_ru"] = "Обновлённый раздел"
    later_id = publish(conn, later_manifest, "b" * 40, 2)
    assert later_id > version_id
    assert conn.execute(
        "SELECT manifest FROM content.version WHERE id = %s", (version_id,)
    ).fetchone()[0] == original

    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("UPDATE content.section SET title_ru = 'changed' WHERE version_id = %s", (version_id,))
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute(
                "INSERT INTO content.section (version_id, key, title_ru) VALUES (%s, 'late', 'late')",
                (version_id,),
            )
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("UPDATE content.version SET manifest = '{}' WHERE id = %s", (version_id,))

    manifest["sections"][0]["skills"][0]["worked_example"] = None
    with pytest.raises(ValueError):
        publish(conn, manifest, "c" * 40, 3)
    assert conn.execute("SELECT count(*) FROM content.version").fetchone()[0] == before + 2


def test_teacher_creation_and_student_reset_store_only_hashes(conn):
    teacher_name = "teacher-" + uuid.uuid4().hex[:12]
    password = create_teacher(conn, teacher_name)
    row = conn.execute(
        "SELECT password_hash, role FROM identity.account WHERE username = %s", (teacher_name,)
    ).fetchone()
    assert row[1] == "teacher"
    assert password not in row[0]
    assert PasswordHasher().verify(row[0], password)
    with pytest.raises(psycopg.errors.UniqueViolation):
        create_teacher(conn, teacher_name)

    student_name = "student-" + uuid.uuid4().hex[:12]
    old_hash = PasswordHasher().hash("an-old-password")
    conn.execute(
        "INSERT INTO identity.account (username, password_hash, role) VALUES (%s, %s, 'student')",
        (student_name, old_hash),
    )
    fresh = reset_student(conn, student_name)
    new_hash = conn.execute(
        "SELECT password_hash FROM identity.account WHERE username = %s", (student_name,)
    ).fetchone()[0]
    assert fresh not in new_hash
    assert PasswordHasher().verify(new_hash, fresh)
    with pytest.raises(VerifyMismatchError):
        PasswordHasher().verify(new_hash, "an-old-password")


def test_operator_cli_prints_teacher_credential_once(conn, monkeypatch, capsys):
    username = "teacher-" + uuid.uuid4().hex[:12]
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    assert main(["create-teacher", username]) == 0
    output = capsys.readouterr().out
    assert output.count("Initial credential:") == 1
    password = output.split("Initial credential: ", 1)[1].strip()
    stored = conn.execute(
        "SELECT password_hash FROM identity.account WHERE username = %s", (username,)
    ).fetchone()[0]
    assert password not in stored
    assert PasswordHasher().verify(stored, password)
