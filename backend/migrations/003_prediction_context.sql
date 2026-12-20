ALTER TABLE identity.student ADD CONSTRAINT student_account_class_unique UNIQUE (account_id, class_id);

CREATE TABLE submissions.exercise_context (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    student_id uuid NOT NULL,
    class_id uuid NOT NULL,
    content_version_id bigint NOT NULL,
    exercise_key text NOT NULL,
    kind text NOT NULL CHECK (kind = 'ordinary'),
    opened_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    CHECK (expires_at > opened_at),
    FOREIGN KEY (student_id, class_id) REFERENCES identity.student(account_id, class_id),
    FOREIGN KEY (class_id, content_version_id) REFERENCES identity.class(id, content_version_id),
    FOREIGN KEY (content_version_id, exercise_key) REFERENCES content.exercise(version_id, key)
);
CREATE INDEX context_student_exercise_idx
    ON submissions.exercise_context (student_id, content_version_id, exercise_key, expires_at DESC);

CREATE TABLE submissions.prediction_check (
    student_id uuid NOT NULL REFERENCES identity.student(account_id),
    action_id uuid NOT NULL,
    context_id uuid NOT NULL REFERENCES submissions.exercise_context(id),
    answer text NOT NULL,
    correct boolean NOT NULL,
    actual_output text NOT NULL,
    response jsonb NOT NULL,
    checked_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (student_id, action_id)
);
