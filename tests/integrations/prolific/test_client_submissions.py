import pytest

from integrations.prolific import (
    ProlificClient,
    RejectionCategory,
    Submission,
    SubmissionStatus,
    ValidationError,
)
from tests.integrations.prolific.support import STUDY_ID, TOKEN, StubTransport, json_response

AWAITING = "1a1a1a1a1a1a1a1a1a1a1a1a"
MESSAGE = (
    "Placeholder rejection message written by the operator: "
    "it must explain the decision in at least one hundred characters."
)


def test_list_study_submissions_normalises_statuses_and_field_names(submissions):
    client, transport = submissions

    found = client.list_study_submissions(STUDY_ID)

    assert all(isinstance(submission, Submission) for submission in found)
    assert [submission.id for submission in found] == [
        AWAITING,
        "2b2b2b2b2b2b2b2b2b2b2b2b",
        "3c3c3c3c3c3c3c3c3c3c3c3c",
        "4d4d4d4d4d4d4d4d4d4d4d4d",
    ]
    assert [submission.status for submission in found] == [
        SubmissionStatus.AWAITING_REVIEW,
        SubmissionStatus.APPROVED,
        SubmissionStatus.TIMED_OUT,
        SubmissionStatus.ACTIVE,
    ]
    first, approved, timed_out, _ = found
    assert first.participant_id == "aaaaaaaaaaaaaaaaaaaaaaaa"
    assert first.started_at == "2026-12-22T10:00:00Z"
    assert first.completed_at == "2026-12-22T10:31:00Z"
    assert first.entered_code == "PARLEYCOMPLETED"
    assert first.payment_status is None
    assert first.study_id is None
    assert approved.payment_status == "paid"
    assert timed_out.completed_at is None
    assert (
        transport.requests[0].url
        == f"https://api.prolific.com/api/v1/studies/{STUDY_ID}/submissions/"
    )


def test_list_submissions_follows_pagination_until_a_short_page(submissions):
    client, transport = submissions

    found = client.list_submissions(STUDY_ID, status=SubmissionStatus.AWAITING_REVIEW, page_size=2)

    assert [submission.id for submission in found] == [
        AWAITING,
        "5e5e5e5e5e5e5e5e5e5e5e5e",
        "6f6f6f6f6f6f6f6f6f6f6f6f",
    ]
    assert {submission.study_id for submission in found} == {STUDY_ID}
    first, second = (request.url for request in transport.requests)
    assert f"study={STUDY_ID}" in first
    assert "status=AWAITING_REVIEW" in first
    assert "page=1" in first and "page_size=2" in first
    assert "page=2" in second


def test_an_empty_first_page_ends_the_listing_after_one_request():
    stub = StubTransport(json_response(200, {"results": []}))

    found = ProlificClient(TOKEN, transport=stub).list_submissions(STUDY_ID)

    assert found == []
    assert len(stub.requests) == 1


def test_list_submissions_accepts_the_status_as_prolific_spells_it_in_responses():
    stub = StubTransport(json_response(200, {"results": []}))

    ProlificClient(TOKEN, transport=stub).list_submissions(STUDY_ID, status="AWAITING REVIEW")

    assert "status=AWAITING_REVIEW" in stub.requests[0].url


def test_an_unknown_status_is_refused_before_any_request():
    stub = StubTransport()

    with pytest.raises(ValueError, match="banana"):
        ProlificClient(TOKEN, transport=stub).list_submissions(STUDY_ID, status="banana")

    assert stub.requests == []


def test_get_submission(submissions):
    client, transport = submissions

    submission = client.get_submission(AWAITING)

    assert submission.id == AWAITING
    assert submission.participant_id == "aaaaaaaaaaaaaaaaaaaaaaaa"
    assert submission.status == SubmissionStatus.AWAITING_REVIEW
    assert submission.study_id == STUDY_ID
    assert submission.entered_code == "PARLEYCOMPLETED"
    assert transport.requests[0].url == f"https://api.prolific.com/api/v1/submissions/{AWAITING}/"


def test_approve(submissions):
    client, transport = submissions

    submission = client.approve(AWAITING)

    assert submission.status == SubmissionStatus.APPROVED
    assert submission.payment_status == "pending"
    request = transport.requests[0]
    assert request.method == "POST"
    assert request.url == f"https://api.prolific.com/api/v1/submissions/{AWAITING}/transition/"
    assert request.json == {"action": "APPROVE"}


def test_reject(submissions):
    client, transport = submissions

    submission = client.reject(AWAITING, message=MESSAGE, category=RejectionCategory.FAILED_CHECK)

    assert submission.status == SubmissionStatus.REJECTED
    assert transport.requests[0].json == {
        "action": "REJECT",
        "message": MESSAGE,
        "rejection_category": "FAILED_CHECK",
    }


@pytest.mark.parametrize("message", ["", "x" * 99])
def test_reject_refuses_a_message_shorter_than_100_characters(message):
    stub = StubTransport()

    with pytest.raises(ValueError, match="100"):
        ProlificClient(TOKEN, transport=stub).reject(
            AWAITING, message=message, category=RejectionCategory.FAILED_CHECK
        )

    assert stub.requests == []


def test_reject_requires_a_known_category():
    stub = StubTransport()

    with pytest.raises(ValueError, match="banana"):
        ProlificClient(TOKEN, transport=stub).reject(AWAITING, message=MESSAGE, category="banana")

    assert stub.requests == []


def test_prolifics_own_rejection_is_surfaced_as_a_validation_error(submissions):
    client, _ = submissions

    with pytest.raises(ValidationError) as info:
        client.transition_submission(
            AWAITING, "REJECT", message="too short", rejection_category="FAILED_CHECK"
        )

    assert info.value.status == 400
    assert "Message must be at least 100 characters long." in str(info.value)


def test_bulk_approve(submissions):
    client, transport = submissions

    reply = client.bulk_approve([AWAITING, "5e5e5e5e5e5e5e5e5e5e5e5e"])

    assert reply == "The request to bulk approve has been made successfully."
    request = transport.requests[0]
    assert request.url == "https://api.prolific.com/api/v1/submissions/bulk-approve/"
    assert request.json == {"submission_ids": [AWAITING, "5e5e5e5e5e5e5e5e5e5e5e5e"]}


def test_bulk_approve_refuses_an_empty_list():
    stub = StubTransport()

    with pytest.raises(ValueError, match="at least one"):
        ProlificClient(TOKEN, transport=stub).bulk_approve([])

    assert stub.requests == []
