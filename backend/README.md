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

## Draft Phase 1 API (ECL-38)

Run `uvicorn eclever.api:app --reload` from an installed backend. Set
`DATABASE_URL` and `APP_ORIGIN` (default: `http://localhost:5173`). FastAPI
exposes its current OpenAPI draft at `/openapi.json`.

The API uses a 12-hour opaque, HttpOnly, SameSite=Strict session cookie. Write
requests require an exact `Origin` and `X-CSRF-Token` returned by sign-in;
HTTPS origins receive a Secure cookie. The roster API accepts browser-generated
temporary passwords, stores only Argon2id hashes, and returns usernames without
passwords. The web client must retain passwords locally for retry/printing.

Routes currently cover Teacher sign-in, Class creation, consent-backed roster
batches, section opening, Student home/Exercise/Worked Example reads and a
typed Worked Example view event. Reads do not create events. This is an API
draft from the ECL-38 acceptance criteria; endpoint names and response schemas
must be checked against the dated Phase 1 YouTrack attachment before merging.

## Predict checks (ECL-39)

`POST /student/exercises/{key}/contexts` opens or resumes an ordinary Context
for the signed-in Student. Its 14-day expiry is fixed when it opens. GET
`/student/contexts/{id}` reads it without extending expiry or creating events.
`POST /student/contexts/{id}/prediction-checks` accepts a typed answer and an
action UUID, returns Russian correct/incorrect feedback with actual output,
and atomically stores one `prediction_checked` Learning Event. Exact action
retries return the stored result; changed reuse conflicts. Predict creates no
Run, Submission or mastery evidence.

## Code checks (ECL-41)

`POST /student/contexts/{id}/runs` checks visible Test Cases; `POST
/student/contexts/{id}/submissions` checks visible and hidden cases. Both use
the internal runner service configured with `RUNNER_URL` and
`RUNNER_SERVICE_TOKEN`. The runner receives only code and stdin, not expected
outputs or account information. The backend stores a Check and typed Learning
Event; Submit also stores a Submission and one unestimated primary-Skill
observation unless its normalized code duplicates an earlier Submission in
the same Context. The API returns only visible case details and a hidden
failure count. `runner_busy` leaves the action ID unused for retry.

The runner service uses Docker's `runsc` runtime with one-use containers. See
[`runner/README.md`](../runner/README.md). The actual gVisor containment gate
on Yertugan's selected host remains ECL-40; API tests use a fake runner and
are not isolation evidence.

## Teacher read view (ECL-42)

`GET /classes/{class_id}/roster` includes each Student's Submission count for
the last seven days and most recent Submission time. `GET
/classes/{class_id}/students/{student_id}/submissions` returns newest-first
pages of stored Submission code, result, Context/Exercise/version references,
duplicate marker and bounded visible/hidden counts. It never returns hidden
Test Case inputs, expected outputs or detailed results. Only that Class's
Teacher can read it; there is no editing or grading route.
