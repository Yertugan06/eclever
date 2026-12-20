CREATE TABLE identity.class (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    teacher_id uuid NOT NULL REFERENCES identity.account(id),
    content_version_id bigint NOT NULL REFERENCES content.version(id),
    name text NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 120),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, content_version_id)
);

CREATE TABLE identity.consent_confirmation (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    class_id uuid NOT NULL REFERENCES identity.class(id),
    teacher_id uuid NOT NULL REFERENCES identity.account(id),
    statement text NOT NULL CHECK (length(trim(statement)) > 0),
    confirmed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, class_id)
);

CREATE TABLE identity.student (
    account_id uuid PRIMARY KEY REFERENCES identity.account(id),
    class_id uuid NOT NULL REFERENCES identity.class(id),
    consent_confirmation_id uuid NOT NULL,
    display_name text NOT NULL CHECK (length(trim(display_name)) BETWEEN 1 AND 120),
    FOREIGN KEY (consent_confirmation_id, class_id)
        REFERENCES identity.consent_confirmation(id, class_id)
);
CREATE INDEX student_class_id_idx ON identity.student(class_id);

CREATE TABLE identity.roster_batch (
    class_id uuid NOT NULL REFERENCES identity.class(id),
    client_key uuid NOT NULL,
    payload_sha256 char(64) NOT NULL,
    consent_confirmation_id uuid REFERENCES identity.consent_confirmation(id),
    response jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (class_id, client_key)
);

CREATE TABLE identity.opened_section (
    class_id uuid NOT NULL,
    content_version_id bigint NOT NULL,
    section_key text NOT NULL,
    opened_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (class_id, section_key),
    FOREIGN KEY (class_id, content_version_id)
        REFERENCES identity.class(id, content_version_id),
    FOREIGN KEY (content_version_id, section_key)
        REFERENCES content.section(version_id, key)
);

CREATE TABLE identity.session (
    token_sha256 char(64) PRIMARY KEY,
    csrf_sha256 char(64) NOT NULL,
    account_id uuid NOT NULL REFERENCES identity.account(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    CHECK (expires_at > created_at)
);
CREATE INDEX session_account_idx ON identity.session(account_id);

CREATE TABLE learning_analytics.event (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    student_id uuid NOT NULL REFERENCES identity.student(account_id),
    class_id uuid NOT NULL REFERENCES identity.class(id),
    content_version_id bigint NOT NULL REFERENCES content.version(id),
    event_type text NOT NULL,
    action_id uuid NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (student_id, action_id)
);
