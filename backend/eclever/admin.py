"""Local-only Administrator CLI; never expose these commands over HTTP."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess

from argon2 import PasswordHasher
import psycopg
from psycopg.types.json import Jsonb

from eclever.content import manifest_digest, validate_manifest


MIGRATIONS = sorted((Path(__file__).resolve().parent.parent / "migrations").glob("[0-9][0-9][0-9]_*.sql"))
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
        for migration in MIGRATIONS:
            version = int(migration.name[:3])
            found = conn.execute("SELECT 1 FROM public.schema_migration WHERE version = %s", (version,)).fetchone()
            if not found:
                conn.execute(migration.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO public.schema_migration (version) VALUES (%s)", (version,))


def publish(conn: psycopg.Connection, manifest: dict, source_commit: str, approval_pr: int) -> int:
    manifest = validate_manifest(manifest)
    with conn.transaction():
        row = conn.execute(
            "INSERT INTO content.version "
            "(manifest_version, source_commit, approval_pr, digest_sha256, manifest) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (manifest["manifest_version"], source_commit, approval_pr,
             manifest_digest(manifest), Jsonb(manifest)),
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


def _output(argv: list[str], cwd: Path) -> str:
    return subprocess.run(
        argv, cwd=cwd, capture_output=True, text=True, check=True, timeout=30,
    ).stdout.strip()


def _latest_approved_reviewer(reviews: list[dict], author: str, head_commit: str) -> str | None:
    latest: dict[str, dict] = {}
    for review in reviews:
        login = review.get("user", {}).get("login")
        if login and review.get("submitted_at"):
            if login not in latest or review["submitted_at"] > latest[login]["submitted_at"]:
                latest[login] = review
    for login, review in latest.items():
        if (login != author and review.get("state") == "APPROVED"
                and review.get("commit_id") == head_commit):
            return login
    return None


def verify_approved_source(path: Path, commit: str, repository: str) -> int:
    """Require an unchanged manifest from a merged, cross-reviewed PR."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("source commit must be a full 40-character SHA")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("repository must be OWNER/REPO")
    path = path.resolve(strict=True)
    root = Path(_output(["git", "rev-parse", "--show-toplevel"], path.parent)).resolve()
    relative = path.relative_to(root).as_posix()
    if _output(["git", "status", "--porcelain", "--", relative], root):
        raise ValueError("manifest has uncommitted changes")
    blob = subprocess.run(
        ["git", "show", f"{commit}:{relative}"], cwd=root,
        capture_output=True, check=True, timeout=30,
    ).stdout
    if blob != path.read_bytes():
        raise ValueError("manifest differs from the approved commit")
    subprocess.run(
        ["git", "merge-base", "--is-ancestor", commit, "origin/main"],
        cwd=root, capture_output=True, check=True, timeout=30,
    )
    pulls = json.loads(_output(["gh", "api", f"repos/{repository}/commits/{commit}/pulls"], root))
    for pull in pulls:
        if pull.get("merged_at") is None or pull.get("base", {}).get("ref") != "main":
            continue
        number = pull["number"]
        reviews = json.loads(_output(["gh", "api", f"repos/{repository}/pulls/{number}/reviews"], root))
        reviewer = _latest_approved_reviewer(
            reviews, pull.get("user", {}).get("login", ""), pull["head"]["sha"],
        )
        if reviewer:
            return number
    raise ValueError("source commit needs a merged PR approved by another reviewer")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EClever local Administrator commands")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate")
    publication = commands.add_parser("publish-content")
    publication.add_argument("manifest", type=Path)
    publication.add_argument("--commit", required=True)
    publication.add_argument("--repository", default="Yertugan06/eclever")
    teacher = commands.add_parser("create-teacher")
    teacher.add_argument("username")
    reset = commands.add_parser("reset-student")
    reset.add_argument("username")
    args = parser.parse_args(argv)

    with psycopg.connect(database_url()) as conn:
        migrate(conn)
        if args.command == "migrate":
            print("Migrations applied")
        elif args.command == "publish-content":
            approval_pr = verify_approved_source(args.manifest, args.commit, args.repository)
            manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
            version_id = publish(conn, manifest, args.commit, approval_pr)
            print(f"Published Content Version {version_id} from {args.commit} (PR #{approval_pr})")
        elif args.command == "create-teacher":
            password = create_teacher(conn, args.username)
            print(f"Teacher username: {args.username}\nInitial credential: {password}")
        elif args.command == "reset-student":
            password = reset_student(conn, args.username)
            print(f"Student username: {args.username}\nNew credential: {password}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
