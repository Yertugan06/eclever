# Phase 1 backend

The Administrator CLI uses PostgreSQL. Run it on the server with a database URL
that is not committed to the repository:

```sh
python -m pip install -e ./backend
export DATABASE_URL='postgresql://USER:PASSWORD@HOST:5432/eclever'
eclever-admin migrate
eclever-admin publish-content backend/fixtures/phase1-starter.json --commit FULL_APPROVED_SHA
eclever-admin create-teacher teacher-name
eclever-admin reset-student student-name
```

The initial or reset credential appears once on standard output after the
transaction commits. Copy it to a secure channel immediately. The CLI never
stores or logs its plaintext value. `reset-student` applies to accounts created
through the roster journey in ECL-38.

`publish-content` verifies that the manifest bytes match a specified commit on
`origin/main` and that GitHub reports a merged PR with an approval from someone
other than its author at the PR head. It records the manifest version, source
commit and approving PR in PostgreSQL. A missing approval or an unavailable
GitHub API fails closed. Install and authenticate the GitHub CLI on the operator
machine, and update `origin/main` before publishing.

The included starter manifest is synthetic Phase 1 teaching material. Both
project members must review it before a shared demo publication. The later
12-Skill/72-Exercise production gate is separate.

Backend CI runs the content, credential and PostgreSQL persistence checks on
each pull request. Locally, set `TEST_DATABASE_URL` to a disposable PostgreSQL
database and run `python -m pytest backend/tests -q`.
