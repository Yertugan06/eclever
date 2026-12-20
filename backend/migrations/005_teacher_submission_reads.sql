CREATE INDEX submission_student_newest_idx
    ON submissions.submission (student_id, submitted_at DESC, check_id DESC);
