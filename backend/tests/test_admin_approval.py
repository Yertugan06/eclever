from eclever.admin import _latest_approved_reviewer


def test_approval_must_be_from_other_person_on_final_pr_head():
    reviews = [
        {"user": {"login": "author"}, "state": "APPROVED",
         "commit_id": "head", "submitted_at": "2026-12-19T10:00:00Z"},
        {"user": {"login": "teammate"}, "state": "APPROVED",
         "commit_id": "older", "submitted_at": "2026-12-19T11:00:00Z"},
    ]
    assert _latest_approved_reviewer(reviews, "author", "head") is None
    reviews.append({"user": {"login": "teammate"}, "state": "APPROVED",
                    "commit_id": "head", "submitted_at": "2026-12-19T12:00:00Z"})
    assert _latest_approved_reviewer(reviews, "author", "head") == "teammate"
    reviews.append({"user": {"login": "teammate"}, "state": "CHANGES_REQUESTED",
                    "commit_id": "head", "submitted_at": "2026-12-19T13:00:00Z"})
    assert _latest_approved_reviewer(reviews, "author", "head") is None
