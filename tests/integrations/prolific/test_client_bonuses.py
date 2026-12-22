from decimal import Decimal

import pytest

from integrations.prolific import (
    ApiError,
    BonusPaymentError,
    BulkBonus,
    ProlificClient,
    ValidationError,
)
from integrations.prolific.transport import Response
from tests.integrations.prolific.support import STUDY_ID, TOKEN, StubTransport, json_response

BULK_ID = "621014cb8e9e0f81e387021f"
PARTICIPANT_A = "aaaaaaaaaaaaaaaaaaaaaaaa"
PARTICIPANT_B = "bbbbbbbbbbbbbbbbbbbbbbbb"
SET_UP = {
    "id": BULK_ID,
    "total_amount": 462.5,
    "study": STUDY_ID,
    "amount": 350,
    "fees": 112.5,
    "vat": 0,
}


def test_create_bonus_payments_builds_the_documented_csv(bonuses):
    client, transport = bonuses

    bonus = client.create_bonus_payments(
        STUDY_ID, {PARTICIPANT_A: Decimal("1.50"), PARTICIPANT_B: "2.00"}
    )

    assert isinstance(bonus, BulkBonus)
    assert bonus.id == BULK_ID
    assert bonus.study == STUDY_ID
    assert bonus.amount == 350
    assert bonus.fees == 112.5
    assert bonus.vat == 0
    assert bonus.total_amount == 462.5
    request = transport.requests[0]
    assert request.method == "POST"
    assert request.url == "https://api.prolific.com/api/v1/submissions/bonus-payments/"
    assert request.json == {
        "study_id": STUDY_ID,
        "csv_bonuses": "aaaaaaaaaaaaaaaaaaaaaaaa,1.50\nbbbbbbbbbbbbbbbbbbbbbbbb,2.00",
    }


@pytest.mark.parametrize(
    "amount",
    [0, -1, Decimal("-0.01"), "abc", "1.505", Decimal("1.505"), None, "1,00", "nan"],
)
def test_an_invalid_bonus_amount_is_refused_before_any_request(amount):
    stub = StubTransport()

    with pytest.raises(ValueError):
        ProlificClient(TOKEN, transport=stub).create_bonus_payments(
            STUDY_ID, {PARTICIPANT_A: amount}
        )

    assert stub.requests == []


def test_more_than_200_bonuses_are_refused_before_any_request():
    stub = StubTransport()
    bonuses = {f"p{i:04d}": Decimal("1.00") for i in range(201)}

    with pytest.raises(ValueError, match="200"):
        ProlificClient(TOKEN, transport=stub).create_bonus_payments(STUDY_ID, bonuses)

    assert stub.requests == []


@pytest.mark.parametrize("recipient", ["aaaa,bbbb", "aaaa\nbbbb", "aaaa bbbb", ""])
def test_a_recipient_id_that_could_break_the_csv_is_refused(recipient):
    stub = StubTransport()

    with pytest.raises(ValueError, match="recipient"):
        ProlificClient(TOKEN, transport=stub).create_bonus_payments(
            STUDY_ID, {recipient: Decimal("1.00")}
        )

    assert stub.requests == []


def test_an_empty_bonus_list_is_refused():
    stub = StubTransport()

    with pytest.raises(ValueError, match="at least one"):
        ProlificClient(TOKEN, transport=stub).create_bonus_payments(STUDY_ID, {})

    assert stub.requests == []


def test_the_apis_unknown_id_error_is_surfaced(bonuses):
    client, _ = bonuses

    with pytest.raises(ValidationError) as info:
        client.create_bonus_payments(STUDY_ID, {"000000000000000000000000": "1.00"})

    assert info.value.status == 400
    assert "did not take part in the study" in str(info.value)


def test_pay_bonus_payments(bonuses):
    client, transport = bonuses

    reply = client.pay_bonus_payments(BULK_ID)

    assert reply == "Bonus payments are being processed."
    request = transport.requests[0]
    assert request.method == "POST"
    assert request.url == f"https://api.prolific.com/api/v1/bulk-bonus-payments/{BULK_ID}/pay/"
    assert request.body is None


def test_pay_bonuses_sets_up_then_pays_exactly_once(bonuses):
    client, transport = bonuses

    bonus = client.pay_bonuses(
        STUDY_ID, {PARTICIPANT_A: Decimal("1.50"), PARTICIPANT_B: Decimal("2.00")}
    )

    assert bonus.id == BULK_ID
    assert [request.url for request in transport.requests] == [
        "https://api.prolific.com/api/v1/submissions/bonus-payments/",
        f"https://api.prolific.com/api/v1/bulk-bonus-payments/{BULK_ID}/pay/",
    ]


def test_a_failed_pay_keeps_the_bulk_bonus_id_and_warns_against_retrying():
    stub = StubTransport(json_response(201, SET_UP), Response(502, {}, b"Bad gateway"))
    client = ProlificClient(TOKEN, transport=stub)

    with pytest.raises(BonusPaymentError) as info:
        client.pay_bonuses(STUDY_ID, {PARTICIPANT_A: Decimal("1.50")})

    err = info.value
    assert err.bulk_bonus_id == BULK_ID
    assert isinstance(err.__cause__, ApiError)
    assert BULK_ID in str(err)
    assert "not idempotent" in str(err)
    assert len(stub.requests) == 2
