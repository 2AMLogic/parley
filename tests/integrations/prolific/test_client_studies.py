import re

import pytest

from integrations.prolific import CompletionCode, MissingTokenError, ProlificClient
from integrations.prolific.models import Study
from integrations.prolific.transport import Response
from tests.integrations.prolific.support import (
    ENTRY_URL,
    STUDY_ID,
    TOKEN,
    StubTransport,
    draft_study_kwargs,
    json_response,
    study_payload,
)


def env_client(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("PROLIFIC_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("PROLIFIC_API_TOKEN", value)


def test_the_token_comes_from_the_environment(monkeypatch):
    env_client(monkeypatch, "env-token")
    stub = StubTransport(json_response(200, {"id": "u1", "email": "researcher@example.com"}))

    me = ProlificClient(transport=stub).me()

    assert me == {"id": "u1", "email": "researcher@example.com"}
    assert stub.requests[0].headers["Authorization"] == "Token env-token"
    assert stub.requests[0].url == "https://api.prolific.com/api/v1/users/me/"


def test_an_explicit_token_wins_over_the_environment(monkeypatch):
    env_client(monkeypatch, "env-token")
    stub = StubTransport(json_response(200, {"id": "u1", "email": "e"}))

    ProlificClient("explicit-token", transport=stub).me()

    assert stub.requests[0].headers["Authorization"] == "Token explicit-token"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_a_missing_token_is_refused_before_any_request(monkeypatch, value):
    env_client(monkeypatch, value)
    stub = StubTransport()

    with pytest.raises(MissingTokenError):
        ProlificClient(transport=stub)

    assert stub.requests == []


def test_the_token_never_appears_in_the_clients_repr_or_str():
    client = ProlificClient(TOKEN, transport=StubTransport())

    assert TOKEN not in repr(client)
    assert TOKEN not in str(client)


def test_create_draft_study_sends_the_documented_request_and_returns_the_study(studies):
    client, transport = studies

    study = client.create_draft_study(**draft_study_kwargs())

    assert isinstance(study, Study)
    assert study.id == STUDY_ID
    assert study.name == "Parley conversation (English first language)"
    assert study.status == "UNPUBLISHED"
    assert study.is_ready_to_publish is True
    assert study.total_available_places == 10
    assert study.estimated_completion_time == 30
    assert study.maximum_allowed_time == 75
    assert study.reward == 300
    assert study.minimum_reward_per_hour == 500
    assert study.peripheral_requirements == ("audio", "microphone")
    assert study.completion_code("COMPLETED") == "PARLEYCOMPLETED"
    assert study.completion_code("OTHER") == "PARLEYNOPARTNER"

    request = transport.requests[0]
    assert request.method == "POST"
    assert request.url == "https://api.prolific.com/api/v1/studies/"
    assert request.headers["Authorization"] == f"Token {TOKEN}"
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["Accept"] == "application/json"
    assert TOKEN not in request.url
    sent = request.json
    assert sent["prolific_id_option"] == "url_parameters"
    assert sent["filters"] == [
        {"filter_id": "first_language", "selected_values": ["e00000000000000000000001"]}
    ]
    assert all(value is not None for value in sent.values())
    assert len(transport.requests) == 1


def test_pairing_codes_of_the_same_type_are_selected_by_payment_action():
    partner_left = CompletionCode("PARLEYPARTNERLEFT", "OTHER", actions=["MANUALLY_REVIEW"])
    no_partner = CompletionCode("PARLEYNOPARTNER", "OTHER", actions=["AUTOMATICALLY_APPROVE"])
    study = Study.from_dict(
        study_payload(completion_codes=[partner_left.to_dict(), no_partner.to_dict()])
    )

    assert study.completion_code("OTHER", action="MANUALLY_REVIEW") == partner_left.code
    assert study.completion_code("OTHER", action="AUTOMATICALLY_APPROVE") == no_partner.code
    with pytest.raises(ValueError, match="multiple completion codes"):
        study.completion_code("OTHER")
    with pytest.raises(KeyError, match="REQUEST_RETURN"):
        study.completion_code("OTHER", action="REQUEST_RETURN")


def test_a_study_without_explicit_completion_codes_gets_a_random_manually_reviewed_one():
    stub = StubTransport(
        json_response(201, study_payload()),
        json_response(201, study_payload(id="second-study")),
    )
    kwargs = draft_study_kwargs()
    del kwargs["completion_codes"]

    client = ProlificClient(TOKEN, transport=stub)
    client.create_draft_study(**kwargs)
    client.create_draft_study(**kwargs)

    codes = [request.json["completion_codes"] for request in stub.requests]
    assert [entry["code_type"] for group in codes for entry in group] == ["COMPLETED", "COMPLETED"]
    assert [entry["actions"] for group in codes for entry in group] == [
        [{"action": "MANUALLY_REVIEW"}],
        [{"action": "MANUALLY_REVIEW"}],
    ]
    first_code = codes[0][0]["code"]
    second_code = codes[1][0]["code"]
    assert first_code != second_code
    assert re.fullmatch(r"[0-9A-F]{12}", first_code)
    assert re.fullmatch(r"[0-9A-F]{12}", second_code)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"external_study_url": "https://parley.example/enter"}, "SESSION_ID"),
        (
            {
                "external_study_url": (
                    "https://parley.example/enter?PROLIFIC_PID={{%PROLIFIC_PID%}}"
                    "&SESSION_ID={{%SESSION_ID%}}"
                )
            },
            "STUDY_ID",
        ),
        ({"external_study_url": ENTRY_URL.replace("?", "#")}, "PROLIFIC_PID"),
        ({"external_study_url": ENTRY_URL + "&SESSION_ID="}, "SESSION_ID"),
        ({"total_available_places": 0}, "total_available_places"),
        ({"total_available_places": True}, "total_available_places"),
        ({"estimated_completion_time": 0}, "estimated_completion_time"),
        ({"estimated_completion_time": 7.5}, "estimated_completion_time"),
        ({"reward": 0}, "reward"),
        ({"reward": -5}, "reward"),
        ({"maximum_allowed_time": 0}, "maximum_allowed_time"),
    ],
)
def test_an_invalid_draft_is_refused_before_any_request(changes, message):
    stub = StubTransport()
    kwargs = draft_study_kwargs() | changes

    with pytest.raises(ValueError, match=message):
        ProlificClient(TOKEN, transport=stub).create_draft_study(**kwargs)

    assert stub.requests == []


def test_the_entry_placeholders_are_not_required_when_prolific_ids_are_not_needed():
    stub = StubTransport(json_response(201, study_payload()))
    kwargs = draft_study_kwargs()
    kwargs.update(
        external_study_url="https://parley.example/enter", prolific_id_option="not_required"
    )

    study = ProlificClient(TOKEN, transport=stub).create_draft_study(**kwargs)

    assert study.id == STUDY_ID
    assert stub.requests[0].json["prolific_id_option"] == "not_required"


def test_omitted_optional_fields_are_not_sent():
    stub = StubTransport(json_response(201, study_payload()))
    kwargs = draft_study_kwargs()
    for optional in (
        "internal_name",
        "maximum_allowed_time",
        "filters",
        "device_compatibility",
        "peripheral_requirements",
    ):
        del kwargs[optional]

    ProlificClient(TOKEN, transport=stub).create_draft_study(**kwargs)

    sent = stub.requests[0].json
    assert set(sent) == {
        "name",
        "description",
        "external_study_url",
        "prolific_id_option",
        "total_available_places",
        "estimated_completion_time",
        "reward",
        "completion_codes",
    }


def test_get_study(studies):
    client, transport = studies

    study = client.get_study(STUDY_ID)

    assert study.id == STUDY_ID
    assert study.status == "UNPUBLISHED"
    assert transport.requests[0].method == "GET"
    assert transport.requests[0].url == f"https://api.prolific.com/api/v1/studies/{STUDY_ID}/"


def test_publish_study(studies):
    client, transport = studies

    study = client.publish_study(STUDY_ID)

    assert study.status == "ACTIVE"
    request = transport.requests[0]
    assert request.method == "POST"
    assert request.url == f"https://api.prolific.com/api/v1/studies/{STUDY_ID}/transition/"
    assert request.json == {"action": "PUBLISH"}


def test_schedule_study(studies):
    client, transport = studies

    study = client.schedule_study(STUDY_ID, publish_at="2026-12-23T12:00:00Z")

    assert study.status == "SCHEDULED"
    assert transport.requests[0].json == {
        "action": "SCHEDULE_PUBLISH",
        "publish_at": "2026-12-23T12:00:00Z",
    }


def test_pause_resume_and_stop_send_the_matching_actions(studies):
    client, transport = studies

    assert client.pause_study(STUDY_ID).status == "PAUSED"
    assert client.resume_study(STUDY_ID).status == "ACTIVE"
    assert client.stop_study(STUDY_ID).status == "COMPLETED"
    assert [request.json for request in transport.requests] == [
        {"action": "PAUSE"},
        {"action": "START"},
        {"action": "STOP"},
    ]


@pytest.mark.parametrize(
    ("args", "kwargs", "message"),
    [
        (("LAUNCH",), {}, "LAUNCH"),
        (("SCHEDULE_PUBLISH",), {}, "publish_at"),
        (("PUBLISH",), {"publish_at": "2026-12-23T12:00:00Z"}, "SCHEDULE_PUBLISH"),
    ],
)
def test_an_impossible_transition_is_refused_before_any_request(args, kwargs, message):
    stub = StubTransport()

    with pytest.raises(ValueError, match=message):
        ProlificClient(TOKEN, transport=stub).transition_study(STUDY_ID, *args, **kwargs)

    assert stub.requests == []


def test_study_cost_defaults_to_incurred_costs(studies):
    client, transport = studies

    cost = client.study_cost(STUDY_ID)

    assert cost["rewards"]["rewards"] == {"amount": 900, "currency": "USD"}
    assert transport.requests[0].url == f"https://api.prolific.com/api/v1/studies/{STUDY_ID}/cost/"


def test_study_cost_can_request_a_projection(studies):
    client, transport = studies

    cost = client.study_cost(STUDY_ID, is_projected=True)

    assert cost["rewards"]["rewards"] == {"amount": 3000, "currency": "USD"}
    assert transport.requests[0].url.endswith(f"/studies/{STUDY_ID}/cost/?is_projected=true")


def test_me(studies):
    client, _ = studies

    assert client.me() == {"id": "5e0000000000000000000001", "email": "researcher@example.com"}


def test_create_test_participant_and_test_study(studies):
    client, transport = studies

    participant_id = client.create_test_participant("parley-test-participant@example.com")
    test_study = client.create_test_study(STUDY_ID)

    assert participant_id == "e00000000000000000000042"
    assert test_study.study_id == "60d9aadeb86739de712faee1"
    assert test_study.study_url == "https://app.prolific.com/studies/placeholder-test-study-url"
    assert transport.requests[0].json == {"email": "parley-test-participant@example.com"}
    assert transport.requests[0].url == "https://api.prolific.com/api/v1/researchers/participants/"
    assert (
        transport.requests[1].url
        == f"https://api.prolific.com/api/v1/studies/{STUDY_ID}/test-study"
    )
    assert transport.requests[1].body is None


def test_a_base_url_can_be_overridden_for_a_recording_or_a_proxy():
    stub = StubTransport(Response(200, {"Content-Type": "application/json"}, b'{"id": "u1"}'))

    ProlificClient(TOKEN, transport=stub, base_url="http://localhost:8080/api/v1").me()

    assert stub.requests[0].url == "http://localhost:8080/api/v1/users/me/"


def test_every_cassette_request_carries_the_token_only_in_the_header(studies):
    client, transport = studies
    kwargs = draft_study_kwargs()

    client.create_draft_study(**kwargs)
    client.publish_study(STUDY_ID)
    client.get_study(STUDY_ID)

    for request in transport.requests:
        assert request.headers["Authorization"] == f"Token {TOKEN}"
        assert TOKEN not in request.url
        assert TOKEN.encode() not in (request.body or b"")
