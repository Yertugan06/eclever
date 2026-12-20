"""Local-only Administrator CLI; never expose these commands over HTTP."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import secrets

from argon2 import PasswordHasher
import psycopg
from psycopg.types.json import Jsonb

from eclever.content import manifest_digest, validate_manifest


MIGRATION = Path(__file__).resolve().parent.parent / "migrations" / "001_phase1_foundation.sql"
USERNAME = re.compile(r"^[a-z][a-z0-9-]{2,63}$")


def database_url() -> str:
    value = os.environ.get("DATABASE_URL")
    if not value:
        raise ValueError("DATABASE_URL is required")
    return value


def migrate(conn: psycopg.Connection) -> None:
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(7343901)")
        conn.execute("CREATE TABLE IF NOT EXISTS public.schema_migration (version integer PRIMARY KEY)")
        found = conn.execute("SELECT 1 FROM public.schema_migration WHERE version = 1").fetchone()
        if not found:
            conn.execute(MIGRATION.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO public.schema_migration (version) VALUES (1)")


def publish(conn: psycopg.Connection, manifest: dict) -> int:
    manifest = validate_manifest(manifest)
    with conn.transaction():
        row = conn.execute(
            "INSERT INTO content.version (digest_sha256, manifest) VALUES (%s, %s) RETURNING id",
            (manifest_digest(manifest), Jsonb(manifest)),
        ).fetchone()
        assert row is not None
        version_id = row[0]
        for section in manifest["sections"]:
            conn.execute(
                "INSERT INTO content.section (version_id, key, title_ru) VALUES (%s, %s, %s)",
                (version_id, section["key"], section["title_ru"]),
            )
            for skill in section["skills"]:
                conn.execute(
                    "INSERT INTO content.skill (version_id, key, section_key, title_ru) "
                    "VALUES (%s, %s, %s, %s)",
                    (version_id, skill["key"], section["key"], skill["title_ru"]),
                )
                example = skill["worked_example"]
                conn.execute(
                    "INSERT INTO content.worked_example (version_id, skill_key, code, steps_ru) "
                    "VALUES (%s, %s, %s, %s)",
                    (version_id, skill["key"], example["code"], Jsonb(example["steps_ru"])),
                )
                for exercise in skill["exercises"]:
                    conn.execute(
                        "INSERT INTO content.exercise "
                        "(version_id, key, skill_key, kind, difficulty, prompt_ru, starter_code, "
                        "expected_output, reference_solution) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        (
                            version_id, exercise["key"], skill["key"], exercise["kind"],
                            exercise["difficulty"], exercise["prompt_ru"], exercise["starter_code"],
                            exercise.get("expected_output"), exercise.get("reference_solution"),
                        ),
                    )
                    for case_no, case in enumerate(exercise.get("test_cases", []), start=1):
                        conn.execute(
                            "INSERT INTO content.test_case "
                            "(version_id, exercise_key, case_no, visible, stdin, expected_output) "
                            "VALUES (%s, %s, %s, %s, %s, %s)",
                            (version_id, exercise["key"], case_no, case["visible"],
                             case["stdin"], case["expected_output"]),
                        )
        for section in manifest["sections"]:
            for skill in section["skills"]:
                for prerequisite in skill["prerequisites"]:
                    conn.execute(
                        "INSERT INTO content.prerequisite "
                        "(version_id, skill_key, prerequisite_key) VALUES (%s, %s, %s)",
                        (version_id, skill["key"], prerequisite),
                    )
        conn.execute("UPDATE content.version SET published_at = now() WHERE id = %s", (version_id,))
    return version_id


def _credential() -> tuple[str, str]:
    password = secrets.token_urlsafe(24)
    return password, PasswordHasher().hash(password)


def create_teacher(conn: psycopg.Connection, username: str) -> str:
    if not USERNAME.fullmatch(username):
        raise ValueError("username must be 3–64 lowercase ASCII letters, digits or hyphens")
    password, password_hash = _credential()
    with conn.transaction():
        conn.execute(
            "INSERT INTO identity.account (username, password_hash, role) VALUES (%s, %s, 'teacher')",
            (username, password_hash),
        )
    return password


def reset_student(conn: psycopg.Connection, username: str) -> str:
    password, password_hash = _credential()
    with conn.transaction():
        row = conn.execute(
            "UPDATE identity.account SET password_hash = %s "
            "WHERE username = %s AND role = 'student' RETURNING id",
            (password_hash, username),
        ).fetchone()
        if row is None:
            raise ValueError("Student account not found")
    return password


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EClever local Administrator commands")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate")
    publication = commands.add_parser("publish")
    publication.add_argument("manifest", type=Path)
    teacher = commands.add_parser("create-teacher")
    teacher.add_argument("username")
    reset = commands.add_parser("reset-student")
    reset.add_argument("username")
    args = parser.parse_args(argv)

    with psycopg.connect(database_url()) as conn:
        migrate(conn)
        if args.command == "migrate":
            print("Migration 1 applied")
        elif args.command == "publish":
            manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
            version_id = publish(conn, manifest)
            print(f"Published Content Version {version_id}")
        elif args.command == "create-teacher":
            password = create_teacher(conn, args.username)
            print(f"Teacher username: {args.username}\nInitial credential: {password}")
        elif args.command == "reset-student":
            password = reset_student(conn, args.username)
            print(f"Student username: {args.username}\nNew credential: {password}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
