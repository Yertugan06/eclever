CREATE SCHEMA IF NOT EXISTS knowledge;

CREATE TABLE submissions.code_check (
    id uuid PRIMARY KEY,
    student_id uuid NOT NULL REFERENCES identity.student(account_id),
    context_id uuid NOT NULL REFERENCES submissions.exercise_context(id),
    action_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('run', 'submit')),
    code text NOT NULL,
    normalized_code_sha256 char(64) NOT NULL,
    request_sha256 char(64) NOT NULL,
    active_seconds integer NOT NULL CHECK (active_seconds BETWEEN 0 AND 3600),
    passed boolean NOT NULL,
    response jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (student_id, action_id)
);
CREATE INDEX code_check_context_idx ON submissions.code_check(context_id, created_at DESC);

CREATE TABLE submissions.submission (
    check_id uuid PRIMARY KEY REFERENCES submissions.code_check(id),
    student_id uuid NOT NULL REFERENCES identity.student(account_id),
    context_id uuid NOT NULL REFERENCES submissions.exercise_context(id),
    normalized_code_sha256 char(64) NOT NULL,
    duplicate_of uuid REFERENCES submissions.submission(check_id),
    submitted_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX submission_context_code_idx
    ON submissions.submission(context_id, normalized_code_sha256, submitted_at);

CREATE TABLE knowledge.observation (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    submission_check_id uuid NOT NULL UNIQUE REFERENCES submissions.submission(check_id),
    student_id uuid NOT NULL REFERENCES identity.student(account_id),
    content_version_id bigint NOT NULL,
    primary_skill_key text NOT NULL,
    estimated boolean NOT NULL DEFAULT false CHECK (estimated = false),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (content_version_id, primary_skill_key)
        REFERENCES content.skill(version_id, key)
);
