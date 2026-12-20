CREATE SCHEMA IF NOT EXISTS identity;
CREATE SCHEMA IF NOT EXISTS content;
CREATE SCHEMA IF NOT EXISTS submissions;
CREATE SCHEMA IF NOT EXISTS learning_analytics;

CREATE TABLE IF NOT EXISTS identity.account (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    username text NOT NULL UNIQUE CHECK (username ~ '^[a-z][a-z0-9-]{2,63}$'),
    password_hash text NOT NULL CHECK (length(password_hash) > 20),
    role text NOT NULL CHECK (role IN ('teacher', 'student')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS content.version (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    manifest_version text NOT NULL UNIQUE,
    source_commit char(40) NOT NULL CHECK (source_commit ~ '^[0-9a-f]{40}$'),
    approval_pr integer NOT NULL CHECK (approval_pr > 0),
    digest_sha256 char(64) NOT NULL,
    manifest jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz
);

CREATE TABLE IF NOT EXISTS content.section (
    version_id bigint NOT NULL REFERENCES content.version(id),
    key text NOT NULL,
    title_ru text NOT NULL,
    PRIMARY KEY (version_id, key)
);

CREATE TABLE IF NOT EXISTS content.skill (
    version_id bigint NOT NULL,
    key text NOT NULL,
    section_key text NOT NULL,
    title_ru text NOT NULL,
    PRIMARY KEY (version_id, key),
    FOREIGN KEY (version_id, section_key) REFERENCES content.section(version_id, key)
);

CREATE TABLE IF NOT EXISTS content.prerequisite (
    version_id bigint NOT NULL,
    skill_key text NOT NULL,
    prerequisite_key text NOT NULL,
    PRIMARY KEY (version_id, skill_key, prerequisite_key),
    CHECK (skill_key <> prerequisite_key),
    FOREIGN KEY (version_id, skill_key) REFERENCES content.skill(version_id, key),
    FOREIGN KEY (version_id, prerequisite_key) REFERENCES content.skill(version_id, key)
);

CREATE TABLE IF NOT EXISTS content.worked_example (
    version_id bigint NOT NULL,
    skill_key text NOT NULL,
    code text NOT NULL,
    steps_ru jsonb NOT NULL,
    PRIMARY KEY (version_id, skill_key),
    FOREIGN KEY (version_id, skill_key) REFERENCES content.skill(version_id, key)
);

CREATE TABLE IF NOT EXISTS content.exercise (
    version_id bigint NOT NULL,
    key text NOT NULL,
    skill_key text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('predict', 'write', 'fix', 'modify')),
    difficulty smallint NOT NULL CHECK (difficulty BETWEEN 1 AND 3),
    prompt_ru text NOT NULL,
    starter_code text NOT NULL,
    expected_output text,
    reference_solution text,
    PRIMARY KEY (version_id, key),
    FOREIGN KEY (version_id, skill_key) REFERENCES content.skill(version_id, key),
    CHECK ((kind = 'predict' AND expected_output IS NOT NULL AND reference_solution IS NULL)
        OR (kind <> 'predict' AND expected_output IS NULL AND reference_solution IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS content.test_case (
    version_id bigint NOT NULL,
    exercise_key text NOT NULL,
    case_no integer NOT NULL CHECK (case_no > 0),
    visible boolean NOT NULL,
    stdin text NOT NULL,
    expected_output text NOT NULL,
    PRIMARY KEY (version_id, exercise_key, case_no),
    FOREIGN KEY (version_id, exercise_key) REFERENCES content.exercise(version_id, key)
);

CREATE OR REPLACE FUNCTION content.guard_version_row() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'published content versions cannot be deleted';
    END IF;
    IF OLD.published_at IS NOT NULL OR NEW.published_at IS NULL
       OR NEW.id <> OLD.id OR NEW.manifest_version <> OLD.manifest_version
       OR NEW.source_commit <> OLD.source_commit OR NEW.approval_pr <> OLD.approval_pr
       OR NEW.digest_sha256 <> OLD.digest_sha256
       OR NEW.manifest <> OLD.manifest OR NEW.created_at <> OLD.created_at THEN
        RAISE EXCEPTION 'content version is immutable';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION content.guard_content_row() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    published timestamptz;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'content rows are immutable';
    END IF;
    SELECT published_at INTO published FROM content.version WHERE id = NEW.version_id FOR UPDATE;
    IF published IS NOT NULL THEN
        RAISE EXCEPTION 'published content is immutable';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER immutable_version BEFORE UPDATE OR DELETE ON content.version
FOR EACH ROW EXECUTE FUNCTION content.guard_version_row();
CREATE TRIGGER immutable_section BEFORE INSERT OR UPDATE OR DELETE ON content.section
FOR EACH ROW EXECUTE FUNCTION content.guard_content_row();
CREATE TRIGGER immutable_skill BEFORE INSERT OR UPDATE OR DELETE ON content.skill
FOR EACH ROW EXECUTE FUNCTION content.guard_content_row();
CREATE TRIGGER immutable_prerequisite BEFORE INSERT OR UPDATE OR DELETE ON content.prerequisite
FOR EACH ROW EXECUTE FUNCTION content.guard_content_row();
CREATE TRIGGER immutable_worked_example BEFORE INSERT OR UPDATE OR DELETE ON content.worked_example
FOR EACH ROW EXECUTE FUNCTION content.guard_content_row();
CREATE TRIGGER immutable_exercise BEFORE INSERT OR UPDATE OR DELETE ON content.exercise
FOR EACH ROW EXECUTE FUNCTION content.guard_content_row();
CREATE TRIGGER immutable_test_case BEFORE INSERT OR UPDATE OR DELETE ON content.test_case
FOR EACH ROW EXECUTE FUNCTION content.guard_content_row();
