from dataclasses import replace
from urllib.parse import urlsplit

import pytest

from integrations.prolific.models import Submission
from integrations.prolific.studies import (
    AUTOMATICALLY_APPROVE,
    ENTRY_PLACEHOLDERS,
    MANUALLY_REVIEW,
    CompletionCode,
    choice_ids_for_labels,
    completion_redirect_url,
    composite_filter,
    entry_url,
    find_filter,
    range_filter,
    required_entry_placeholders,
    select_filter,
    verify_entry,
)

CATALOG = [
    {
        "filter_id": "first_language",
        "title": "First Language",
        "type": "select",
        "choices": {"c1": "English", "c2": "Spanish", "c3": "Other"},
    },
    {
        "filter_id": "current-country-of-residence",
        "title": "Current Country of Residence",
        "type": "select",
        "choices": {"c11": "United States", "c12": "United Kingdom", "c13": "Spain"},
    },
    {
        "filter_id": "age",
        "title": "Age",
        "type": "range",
        "data_type": "integer",
        "min": 18,
        "max": 100,
    },
]

FULL_ENTRY_URL = "https://parley.example/enter?" + "&".join(
    f"{name}={{{{%{name}%}}}}" for name in ENTRY_PLACEHOLDERS
)


def test_entry_url_adds_the_three_prolific_placeholders():
    url = entry_url("https://parley.example/enter")

    assert url == FULL_ENTRY_URL
    assert "PROLIFIC_PID={{%PROLIFIC_PID%}}" in url
    assert "STUDY_ID={{%STUDY_ID%}}" in url
    assert "SESSION_ID={{%SESSION_ID%}}" in url


def test_entry_url_keeps_the_parameters_already_on_the_site_url():
    url = entry_url("https://parley.example/enter?lang=es")

    assert url.startswith("https://parley.example/enter?lang=es&")
    assert "SESSION_ID={{%SESSION_ID%}}" in url


@pytest.mark.parametrize("query", ["", "?lang=es&tag=a%2Bb&tag=c"])
def test_entry_url_adds_placeholders_to_the_query_before_a_fragment(query):
    url = entry_url(f"https://parley.example/enter{query}#consent")

    assert urlsplit(url).fragment == "consent"
    assert urlsplit(url).query.endswith(urlsplit(FULL_ENTRY_URL).query)
    if query:
        assert urlsplit(url).query.startswith(query[1:] + "&")
    assert required_entry_placeholders(url) == ()


@pytest.mark.parametrize("existing_key", ["STUDY_ID", "%53TUDY_ID"])
def test_entry_url_refuses_existing_prolific_query_keys(existing_key):
    with pytest.raises(ValueError, match="STUDY_ID"):
        entry_url(f"https://parley.example/enter?{existing_key}=#consent")


@pytest.mark.parametrize(
    "site_url", ["http://parley.example/enter", "parley.example/enter", "https:///enter", ""]
)
def test_entry_url_requires_an_https_site_url(site_url):
    with pytest.raises(ValueError, match="https"):
        entry_url(site_url)


def test_required_entry_placeholders_lists_what_is_missing():
    assert required_entry_placeholders(FULL_ENTRY_URL) == ()
    assert required_entry_placeholders(
        "https://parley.example/enter?PROLIFIC_PID={{%PROLIFIC_PID%}}"
    ) == (
        "STUDY_ID",
        "SESSION_ID",
    )


@pytest.mark.parametrize(
    "url",
    [
        FULL_ENTRY_URL + "&STUDY_ID={{%STUDY_ID%}}",
        FULL_ENTRY_URL + "&%53TUDY_ID=",
        FULL_ENTRY_URL.replace("STUDY_ID={{%STUDY_ID%}}", "other={{%STUDY_ID%}}"),
        FULL_ENTRY_URL.replace("STUDY_ID={{%STUDY_ID%}}", "STUDY_ID={{%SESSION_ID%}}"),
        FULL_ENTRY_URL.replace("STUDY_ID={{%STUDY_ID%}}", "STUDY_ID=%7B%7B%25STUDY_ID%25%7D%7D"),
        FULL_ENTRY_URL.replace("&STUDY_ID={{%STUDY_ID%}}", "") + "#STUDY_ID={{%STUDY_ID%}}",
    ],
)
def test_required_entry_placeholders_rejects_misplaced_or_duplicate_values(url):
    assert required_entry_placeholders(url) == ("STUDY_ID",)


def test_completion_redirect_url_points_at_prolific_and_encodes_the_code():
    assert (
        completion_redirect_url("ABC123")
        == "https://app.prolific.com/submissions/complete?cc=ABC123"
    )
    assert (
        completion_redirect_url("A&B") == "https://app.prolific.com/submissions/complete?cc=A%26B"
    )


def test_completion_redirect_url_requires_a_code():
    with pytest.raises(ValueError):
        completion_redirect_url("")


def test_filters_match_the_documented_shapes():
    assert select_filter("first_language", ["c1", "c2"]) == {
        "filter_id": "first_language",
        "selected_values": ["c1", "c2"],
    }
    assert range_filter("age", lower=18) == {"filter_id": "age", "selected_range": {"lower": 18}}
    assert range_filter("approval_rate", lower=95, upper=100) == {
        "filter_id": "approval_rate",
        "selected_range": {"lower": 95, "upper": 100},
    }
    assert composite_filter(
        "or", select_filter("first_language", ["c2"]), range_filter("age", lower=18)
    ) == {
        "filter_id": "or",
        "selected_filters": [
            {"filter_id": "first_language", "selected_values": ["c2"]},
            {"filter_id": "age", "selected_range": {"lower": 18}},
        ],
    }


def test_filters_need_values():
    with pytest.raises(ValueError):
        select_filter("first_language", [])
    with pytest.raises(ValueError):
        range_filter("age")
    with pytest.raises(ValueError):
        composite_filter("maybe", select_filter("first_language", ["c1"]))
    with pytest.raises(ValueError):
        composite_filter("and")


def test_completion_code_serialises_to_the_documented_shape():
    code = CompletionCode(
        "ABC123",
        "COMPLETED",
        actions=[
            MANUALLY_REVIEW,
            {"action": "ADD_TO_PARTICIPANT_GROUP", "participant_group": "g1"},
        ],
    )

    assert code.to_dict() == {
        "code": "ABC123",
        "code_type": "COMPLETED",
        "actions": [
            {"action": "MANUALLY_REVIEW"},
            {"action": "ADD_TO_PARTICIPANT_GROUP", "participant_group": "g1"},
        ],
    }
    assert MANUALLY_REVIEW == {"action": "MANUALLY_REVIEW"}
    assert AUTOMATICALLY_APPROVE == {"action": "AUTOMATICALLY_APPROVE"}


def test_a_completion_code_without_a_value_gets_a_random_one():
    first = CompletionCode(None, "COMPLETED")
    second = CompletionCode(None, "COMPLETED")

    assert first.code != second.code
    assert first.to_dict()["actions"] == [{"action": "MANUALLY_REVIEW"}]
    assert second.to_dict()["code_type"] == "COMPLETED"


def test_completion_codes_are_unique_inside_a_study():
    codes = [CompletionCode("ABC", "COMPLETED"), CompletionCode("ABC", "OTHER")]
    with pytest.raises(ValueError, match="ABC"):
        CompletionCode.check_unique(codes)


def test_choice_ids_for_labels_matches_labels_case_insensitively():
    ids = choice_ids_for_labels(CATALOG, "first_language", ["spanish", " ENGLISH "])

    assert ids == ["c2", "c1"]


def test_choice_ids_for_labels_deduplicates():
    assert choice_ids_for_labels(CATALOG, "first_language", ["Spanish", "SPANISH"]) == ["c2"]


def test_an_unknown_choice_label_names_the_available_choices():
    with pytest.raises(KeyError) as info:
        choice_ids_for_labels(CATALOG, "first_language", ["French"])

    message = info.value.args[0]
    assert "French" in message
    assert "English" in message and "Spanish" in message


def test_an_unknown_filter_id_names_the_filters_in_the_catalog():
    with pytest.raises(KeyError) as info:
        choice_ids_for_labels(CATALOG, "fluent_language", ["Spanish"])

    message = info.value.args[0]
    assert "fluent_language" in message
    assert "first_language" in message


def test_find_filter_returns_the_catalog_entry():
    assert find_filter(CATALOG, "age") == CATALOG[2]
    with pytest.raises(KeyError):
        find_filter(CATALOG, "handedness")


def test_verify_entry_accepts_only_the_matching_active_submission():
    submission = Submission(
        id="s1",
        participant_id="p1",
        status="ACTIVE",
        started_at="2026-12-22T10:00:00Z",
        study_id="st1",
    )

    assert verify_entry(submission, prolific_pid="p1", study_id="st1")
    assert not verify_entry(submission, prolific_pid="p2", study_id="st1")
    assert not verify_entry(submission, prolific_pid="p1", study_id="st2")
    assert not verify_entry(replace(submission, status="AWAITING_REVIEW"), "p1", "st1")
    assert not verify_entry(replace(submission, status="TIMED-OUT"), "p1", "st1")
