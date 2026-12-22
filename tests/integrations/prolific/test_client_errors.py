import pytest

from integrations.prolific import (
    ApiError,
    AuthenticationError,
    NotFoundError,
    ProlificError,
    RateLimitError,
    ValidationError,
)
from tests.integrations.prolific.support import STUDY_ID, TOKEN, draft_study_kwargs


def test_a_flat_400_is_a_validation_error_that_keeps_the_api_detail(errors):
    client, _ = errors

    with pytest.raises(ValidationError) as info:
        client.create_draft_study(**draft_study_kwargs())

    err = info.value
    assert err.status == 400
    assert err.error_code == 4001
    assert err.title == "Validation failed"
    assert err.detail == {
        "reward": [
            "Placeholder validation message: the reward is below the minimum for this study."
        ]
    }
    text = str(err)
    assert "400" in text
    assert "Validation failed" in text
    assert "reward" in text
    assert "Placeholder validation message" in text
    assert TOKEN not in text


def test_a_nested_400_is_a_validation_error_too(errors):
    client, _ = errors

    with pytest.raises(ValidationError) as info:
        client.publish_study(STUDY_ID)

    err = info.value
    assert err.status == 400
    assert err.error_code == 4012
    assert err.title == "Study is not ready to publish"
    assert err.detail == "Placeholder message: complete the required study fields first."
    assert "Study is not ready to publish" in str(err)


def test_bad_credentials_are_an_authentication_error(errors):
    client, _ = errors

    with pytest.raises(AuthenticationError) as first:
        client.me()
    with pytest.raises(AuthenticationError) as second:
        client.me()

    assert (first.value.status, second.value.status) == (401, 403)
    assert "Invalid token." in str(first.value)


def test_a_rate_limit_and_a_server_failure_are_reported_with_their_status(errors):
    client, _ = errors

    with pytest.raises(RateLimitError) as limited:
        client.get_study(STUDY_ID)
    with pytest.raises(ApiError) as broken:
        client.get_study(STUDY_ID)

    assert limited.value.status == 429
    assert not isinstance(broken.value, (RateLimitError, ValidationError, AuthenticationError))
    assert broken.value.status == 500
    assert broken.value.raw == "<html><body><h1>Server Error (500)</h1></body></html>"
    assert "Server Error (500)" in str(broken.value)


def test_a_missing_study_is_a_not_found_error(errors):
    client, _ = errors

    with pytest.raises(NotFoundError) as info:
        client.get_study("ffffffffffffffffffffffff")

    assert info.value.status == 404
    assert info.value.detail == "Not found."


def test_the_error_hierarchy_is_part_of_prolific_error():
    for cls in (ApiError, ValidationError, AuthenticationError, NotFoundError, RateLimitError):
        assert issubclass(cls, ProlificError)
    for cls in (ValidationError, AuthenticationError, NotFoundError, RateLimitError):
        assert issubclass(cls, ApiError)
