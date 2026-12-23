"""The rules match invented personal data in both languages and leave ordinary talk alone."""

import pytest

from scenarios.details import fill, record
from screening.patterns import (
    LINKS,
    NOT_NAMES,
    NOT_SPANISH_STREET_NAMES,
    NOT_STREET_NAMES,
    TITLES,
    _fold,
    allowed_names,
    screen_text,
)
from tests.scenarios.support import card
from tests.screening.support import SEED, TODAY


def found(text, kept=None):
    """The (category, matched text) of every flag in ``text``."""
    return [(m.category, text[m.start : m.end]) for m in screen_text(text, allowed_names(kept))]


EMPTY = object()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Call me at 555-0164 before noon.", [("phone", "555-0164")]),
        ("Reach the front desk on (555) 0164.", [("phone", "(555) 0164")]),
        ("The direct line is +1 555 0164.", [("phone", "+1 555 0164")]),
        (
            "It's five five five, zero one six four.",
            [("phone", "five five five, zero one six four")],
        ),
        (
            "Try five fifty-five, oh one sixty-four.",
            [("phone", "five fifty-five, oh one sixty-four")],
        ),
        (
            "You can reach double five, five, zero one six four any time.",
            [("phone", "double five, five, zero one six four")],
        ),
    ],
)
def test_phone_numbers_in_english(text, expected):
    assert found(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Llámame al 555-0164 por la tarde.", [("phone", "555-0164")]),
        (
            "Es quinientos cincuenta y cinco, cero uno seis cuatro.",
            [("phone", "quinientos cincuenta y cinco, cero uno seis cuatro")],
        ),
        (
            "El número es quinientos cincuenta y cinco, cero uno, sesenta y cuatro.",
            [("phone", "quinientos cincuenta y cinco, cero uno, sesenta y cuatro")],
        ),
        (
            "Marca el cinco cinco cinco, cero uno seis cuatro.",
            [("phone", "cinco cinco cinco, cero uno seis cuatro")],
        ),
    ],
)
def test_phone_numbers_in_spanish(text, expected):
    assert found(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Send it to ethan.salazar@example.invalid.", [("email", "ethan.salazar@example.invalid")]),
        (
            "It's ethan dot salazar at example dot invalid.",
            [("email", "ethan dot salazar at example dot invalid")],
        ),
        (
            "Es ethan punto salazar arroba ejemplo punto es.",
            [("email", "ethan punto salazar arroba ejemplo punto es")],
        ),
    ],
)
def test_email_addresses_written_and_spoken(text, expected):
    assert found(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I live at 9923 Alder Lane, Havenbrook.", [("address", "9923 Alder Lane, Havenbrook")]),
        ("It's 12 Elmridge Ave, I think.", [("address", "12 Elmridge Ave")]),
        (
            "412 Maplewood Street, apartment 3B, Fairholm.",
            [("address", "412 Maplewood Street, apartment 3B, Fairholm")],
        ),
        ("Mail it to PO Box 123 there.", [("address", "PO Box 123")]),
        ("Vivo en Pasaje Alder 9923, Havenbrook.", [("address", "Pasaje Alder 9923, Havenbrook")]),
        ("Es avenida Juniper número 12.", [("address", "avenida Juniper número 12")]),
        ("Está en la Calle Hawthorn 9002.", [("address", "Calle Hawthorn 9002")]),
        (
            "Vivo en Calle del Carmen 12, Havenbrook.",
            [("address", "Calle del Carmen 12, Havenbrook")],
        ),
    ],
)
def test_street_addresses_in_both_languages(text, expected):
    assert found(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("My account number is 400123.", [("id_number", "400123")]),
        ("The passport reads X4001234, I believe.", [("id_number", "X4001234")]),
        ("El número de cuenta es 400123.", [("id_number", "400123")]),
        ("El pasaporte es 4001234X.", [("id_number", "4001234X")]),
        ("The reference is PLG-190.", [("id_number", "PLG-190")]),
        ("Son cuatro cero cero uno dos tres.", [("id_number", "cuatro cero cero uno dos tres")]),
        ("It's four zero zero one two three.", [("id_number", "four zero zero one two three")]),
    ],
)
def test_id_like_numbers(text, expected):
    assert found(text) == expected


def test_the_longest_category_wins_where_spans_overlap():
    assert found("It's 12345 Main Street.") == [("address", "12345 Main Street")]
    assert found("Send it to 412 Maplewood Street or call 555-0164.") == [
        ("address", "412 Maplewood Street"),
        ("phone", "555-0164"),
    ]


def test_a_street_address_is_not_also_a_name():
    assert [category for category, _ in found("I live at 9923 Alder Lane.")] == ["address"]


def test_a_name_that_is_not_on_the_card_is_flagged_in_english():
    assert found("Please ask for Marcus Thornton.") == [("name", "Marcus Thornton")]
    assert found("Marcus Thornton will pick it up at three.") == [("name", "Marcus Thornton")]
    assert found("I'll ask Ivy about it.") == [("name", "Ivy")]
    assert found("Dr Whitaker will see you now.") == [("name", "Whitaker")]
    assert found("That's Ethan Salazar's bag.") == [("name", "Ethan Salazar")]


def test_a_name_that_is_not_on_the_card_is_flagged_in_spanish():
    assert found("Pregunte por Marcus Thornton.") == [("name", "Marcus Thornton")]
    assert found("Marcus Thornton viene a las tres.") == [("name", "Marcus Thornton")]
    assert found("Pregúntale a Ivy si quiere.") == [("name", "Ivy")]
    assert found("La doctora Whitaker te atiende.") == [("name", "Whitaker")]
    assert found("Conoce usted a Elena Delgado?") == [("name", "Elena Delgado")]


def test_the_cards_own_names_are_allowed():
    kept = record(fill(card("front-desk-checkin"), seed=SEED, today=TODAY))

    assert found("I'm Ethan Salazar.", kept) == []
    assert found("It's under Salazar.", kept) == []
    assert found("Pregunte por Ethan Salazar.", kept) == []
    assert found("Ethan Salazar's room is ready.", kept) == []


def test_a_name_from_another_fill_is_flagged():
    kept = record(fill(card("front-desk-checkin"), seed=SEED, today=TODAY))
    other = record(fill(card("front-desk-checkin"), seed=SEED + 1, today=TODAY))
    other_name = other["details"]["guest_name"]["text"]["en"]

    assert other_name != kept["details"]["guest_name"]["text"]["en"]
    assert found(f"I'm {other_name}.", kept) == [("name", other_name)]


@pytest.mark.parametrize(
    "text",
    [
        "I think I'm ready and I've brought it.",
        "I can come on Monday or on Wednesday.",
        "The copay is $12.50.",
        "It costs 1,500 dollars.",
        "The price came to 12.50.",
        "Room 101 is on the second floor.",
        "I'll take two at three and four at eight.",
        "Call 911 if it gets worse.",
        "I watch the 2025-2026 season.",
        "Tomorrow is fine for me.",
        "Mañana a las tres.",
        "Nos vemos el Miércoles por la tarde.",
        "Nos vemos el Sábado por la mañana.",
        "Bueno, gracias a Dios.",
        "El uno es para ti.",
        "Tengo dos hijos y tres perros.",
        "A las tres y media.",
        "El precio es de doce con cincuenta.",
        "La calle que va al número 5 está cortada.",
        "It is 5 miles down the road.",
    ],
)
def test_ordinary_talk_is_not_flagged(text):
    assert found(text) == []


def test_a_capitalised_run_that_is_not_a_name_is_left_to_the_reviewer():
    assert found("I flew to New York last week.") == [("name", "New York")]
    assert found("I live in Fairholm now.") == [("name", "Fairholm")]
    assert found("Nos vemos el lunes, vale?") == []


@pytest.mark.parametrize(
    "words",
    [NOT_STREET_NAMES, NOT_SPANISH_STREET_NAMES, TITLES, LINKS, NOT_NAMES],
    ids=["NOT_STREET_NAMES", "NOT_SPANISH_STREET_NAMES", "TITLES", "LINKS", "NOT_NAMES"],
)
def test_every_word_list_entry_equals_its_own_fold(words):
    """A lookup folds the word it tests, so an entry that is not already folded never matches."""
    assert {entry for entry in words if _fold(entry) != entry} == set()


def test_spans_are_character_offsets_into_the_text():
    text = "Call 555-0164 or write to ethan.salazar@example.invalid."

    matches = screen_text(text)

    assert [(m.start, m.end) for m in matches] == [(5, 13), (26, 55)]
    assert [text[m.start : m.end] for m in matches] == ["555-0164", "ethan.salazar@example.invalid"]
