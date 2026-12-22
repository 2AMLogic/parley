"""Every kind of detail is filled with an invented value and rendered in English and Spanish."""

import datetime as dt
import json
import re

import pytest

from scenarios.card import CARDS_DIR, CardError, load_card
from scenarios.details import (
    KINDS,
    MONTHS,
    WEEKDAYS,
    ListError,
    fill,
    load_lists,
    person_names,
    record,
    render,
)
from scenarios.view import half
from tests.scenarios.support import EXAMPLE_IDS, card, write

TODAY = dt.date(2026, 12, 22)
WEEKDAYS_EN = "Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
WEEKDAYS_ES = "lunes|martes|miércoles|jueves|viernes|sábado|domingo"
MONTHS_EN = "January|February|March|April|May|June|July|August|September|October|November|December"
STREETS_EN = "Street|Avenue|Road|Lane|Drive|Terrace"
STREETS_ES = "Calle|Avenida|Camino|Pasaje|Paseo|Plaza"
CODE = r"[BCDFGHJKLMNPQRSTVWXYZ]{3}-\d{3}"
PATTERNS = {
    ("name", "en"): r"^\w+ \w+$",
    ("name", "es"): r"^\w+ \w+$",
    ("phone", "en"): r"^555-01\d\d$",
    ("phone", "es"): r"^555-01\d\d$",
    ("address", "en"): rf"^\d+ \w+ ({STREETS_EN}), \w+$",
    ("address", "es"): rf"^({STREETS_ES}) \w+ \d+, \w+$",
    ("date", "en"): rf"^({WEEKDAYS_EN}), ({MONTHS_EN}) \d{{1,2}}$",
    ("date", "es"): rf"^({WEEKDAYS_ES}), \d{{1,2}} de \w+$",
    ("time", "en"): r"^(8|9|10|11|12|[1-5]):(00|15|30|45) (a\.m\.|p\.m\.)$",
    ("time", "es"): r"^(0[8-9]|1[0-7]):(00|15|30|45)$",
    ("amount", "en"): r"^\$\d+\.\d\d$",
    ("amount", "es"): r"^US\$\d+\.\d\d$",
    ("code", "en"): rf"^{CODE}$",
    ("code", "es"): rf"^{CODE}$",
    ("number", "en"): r"^\d+$",
    ("number", "es"): r"^\d+$",
}
SOURCES = {
    "name": ("front-desk-checkin", "guest_name"),
    "phone": ("front-desk-checkin", "phone"),
    "address": ("lost-property", "home_address"),
    "date": ("front-desk-checkin", "checkout_day"),
    "time": ("pharmacy-pickup", "ready_time"),
    "amount": ("front-desk-checkin", "rate"),
    "code": ("front-desk-checkin", "booking_ref"),
    "number": ("front-desk-checkin", "room_number"),
}
SHARED = ("guest_name", "nights", "checkout_day")
FRONT_DESK = "front-desk-checkin"


def filled(card_id="front-desk-checkin", seed=1):
    return fill(card(card_id), seed=seed, today=TODAY)


class TestLists:
    def test_the_lists_load(self):
        lists = load_lists()

        for key in ("first_names", "last_names", "streets", "cities"):
            assert len(lists[key]) >= 6, key

    def test_street_types_name_the_same_streets_in_both_languages(self):
        types = load_lists()["street_types"]

        assert sorted(types) == ["en", "es"]
        assert len(types["en"]) == len(types["es"])

    def test_no_list_repeats_a_value(self):
        lists = load_lists()

        for key in ("first_names", "last_names", "streets", "cities"):
            assert len(set(lists[key])) == len(lists[key]), key

    def test_a_broken_lists_file_is_reported(self, tmp_path):
        broken = write(tmp_path, "lists.yml", "first_names: [unclosed\n")
        short = write(tmp_path, "short.yml", "first_names: [Ana]\n")
        misaligned = write(
            tmp_path,
            "misaligned.yml",
            "first_names: [Ana]\nlast_names: [Torres]\nstreets: [Alder]\n"
            "street_types: {en: [Street], es: [Calle, Avenida]}\ncities: [Fairholm]\n",
        )

        with pytest.raises(ListError, match="not valid YAML"):
            load_lists(broken)
        with pytest.raises(ListError, match="last_names"):
            load_lists(short)
        with pytest.raises(ListError, match="street_types"):
            load_lists(misaligned)


class TestFill:
    @pytest.mark.parametrize("card_id", EXAMPLE_IDS)
    def test_the_same_seed_gives_the_same_fill(self, card_id):
        first = record(fill(card(card_id), seed=5, today=TODAY))
        second = record(fill(card(card_id), seed=5, today=TODAY))

        assert first == second

    @pytest.mark.parametrize("card_id", EXAMPLE_IDS)
    def test_every_declared_detail_is_filled(self, card_id):
        one = fill(card(card_id), seed=5, today=TODAY)

        assert set(one.details) == set(card(card_id)["details"])

    @pytest.mark.parametrize("kind", sorted(SOURCES))
    def test_separate_seeds_vary(self, kind):
        card_id, key = SOURCES[kind]
        fills = [fill(card(card_id), seed=seed, today=TODAY) for seed in range(40)]

        assert len({repr(one.details[key].value) for one in fills}) > 1, key

    def test_a_date_is_a_day_within_three_weeks_of_today(self):
        for seed in range(30):
            one = fill(card(FRONT_DESK), seed=seed, today=TODAY)
            value = dt.date.fromisoformat(one.details["checkout_day"].value)
            assert TODAY < value <= TODAY + dt.timedelta(days=21)

    def test_a_number_stays_within_its_range(self):
        for seed in range(50):
            one = fill(card(FRONT_DESK), seed=seed, today=TODAY)
            assert 101 <= one.details["room_number"].value <= 499
            assert 1 <= one.details["nights"].value <= 7

    def test_a_number_without_a_range_is_between_one_and_999(self):
        source = card(FRONT_DESK)
        del source["details"]["room_number"]["min"]
        del source["details"]["room_number"]["max"]

        for seed in range(50):
            value = fill(source, seed=seed, today=TODAY).details["room_number"].value
            assert 1 <= value <= 999

    def test_a_range_read_from_yaml_draws_whole_numbers(self, tmp_path):
        text = (CARDS_DIR / f"{FRONT_DESK}.yml").read_text(encoding="utf-8")
        source = load_card(write(tmp_path, "card.yml", text))

        for seed in range(50):
            value = fill(source, seed=seed, today=TODAY).details["room_number"].value
            assert type(value) is int
            assert 101 <= value <= 499

    @pytest.mark.parametrize(("field", "bound"), [("min", 101), ("max", 499)])
    def test_a_range_written_with_a_decimal_point_never_reaches_the_fill(
        self, tmp_path, field, bound
    ):
        text = (CARDS_DIR / f"{FRONT_DESK}.yml").read_text(encoding="utf-8")
        written = f"{field}: {bound},"
        assert text.count(written) == 1
        path = write(tmp_path, "card.yml", text.replace(written, f"{field}: {bound}.0,"))

        with pytest.raises(CardError) as caught:
            fill(load_card(path), seed=1, today=TODAY)
        refused = f"$.details.room_number.{field}: {bound}.0 is not of type 'integer'"
        assert refused in str(caught.value)

    def test_a_name_is_drawn_from_the_lists(self):
        lists = load_lists()

        for seed in range(20):
            value = fill(card(FRONT_DESK), seed=seed, today=TODAY).details["guest_name"].value
            assert value["first"] in lists["first_names"]
            assert value["last"] in lists["last_names"]

    def test_two_names_in_one_fill_are_two_different_people(self):
        source = card("pharmacy-pickup")
        source["details"]["doctor_name"] = dict(source["details"]["customer_name"])
        source["roles"]["A"]["details"].append("doctor_name")
        source["roles"]["B"]["details"].append("doctor_name")

        for seed in range(100):
            one = fill(source, seed=seed, today=TODAY)
            customer = one.details["customer_name"].text["en"]
            assert customer != one.details["doctor_name"].text["en"]

    def test_an_unknown_kind_is_refused(self):
        source = card(FRONT_DESK)
        source["details"]["phone"]["kind"] = "carrier_pigeon"

        with pytest.raises(ValueError, match="unknown detail kind"):
            fill(source, seed=1, today=TODAY)


class TestRendering:
    def test_every_kind_has_a_pattern(self):
        assert {kind for kind, _ in PATTERNS} == set(KINDS)
        assert set(SOURCES) == set(KINDS)

    @pytest.mark.parametrize(("kind", "language"), sorted(PATTERNS))
    def test_every_kind_renders_in_both_languages(self, kind, language):
        card_id, key = SOURCES[kind]
        text = fill(card(card_id), seed=2, today=TODAY).details[key].text[language]

        assert re.match(PATTERNS[(kind, language)], text), text

    def test_an_address_reads_differently_in_each_language(self):
        value = {"number": 412, "street": "Alder", "type": 0, "city": "Fairholm"}

        assert render("address", value, "en") == "412 Alder Street, Fairholm"
        assert render("address", value, "es") == "Calle Alder 412, Fairholm"

    def test_a_date_names_the_weekday(self):
        assert render("date", "2027-01-05", "en") == "Tuesday, January 5"
        assert render("date", "2027-01-05", "es") == "martes, 5 de enero"

    def test_a_time_is_twelve_hour_in_english_and_twenty_four_hour_in_spanish(self):
        assert render("time", "15:30", "en") == "3:30 p.m."
        assert render("time", "15:30", "es") == "15:30"
        assert render("time", "08:00", "en") == "8:00 a.m."
        assert render("time", "12:15", "en") == "12:15 p.m."

    def test_an_amount_keeps_its_cents(self):
        assert render("amount", 1250, "en") == "$12.50"
        assert render("amount", 1250, "es") == "US$12.50"
        assert render("amount", 500, "en") == "$5.00"
        assert render("amount", 5, "es") == "US$0.05"

    def test_a_phone_number_is_the_same_in_both_languages(self):
        assert render("phone", "555-0147", "en") == "555-0147"
        assert render("phone", "555-0147", "es") == "555-0147"

    def test_a_code_and_a_number_are_read_as_written(self):
        assert render("code", "QTK-482", "es") == "QTK-482"
        assert render("number", 214, "en") == "214"


class TestRecord:
    def test_the_record_is_json_and_names_the_card(self):
        data = json.loads(json.dumps(record(filled(seed=3))))

        assert data["card"] == "front-desk-checkin"
        assert data["version"] == 1
        assert set(data["details"]) == set(card(FRONT_DESK)["details"])

    def test_each_detail_keeps_its_kind_its_value_and_its_text(self):
        details = record(filled(seed=3))["details"]
        name = details["guest_name"]

        assert name["kind"] == "name"
        assert sorted(name["text"]) == ["en", "es"]
        assert name["text"]["en"] == f"{name['value']['first']} {name['value']['last']}"
        assert {key: entry["kind"] for key, entry in details.items()} == {
            key: detail["kind"] for key, detail in card(FRONT_DESK)["details"].items()
        }

    def test_person_names_are_kept_by_detail(self):
        one = filled(seed=3)
        first = one.details["guest_name"].value["first"]
        last = one.details["guest_name"].value["last"]

        assert person_names(one) == {
            "guest_name": {"first": first, "last": last, "full": f"{first} {last}"}
        }
        assert set(person_names(filled("pharmacy-pickup", seed=3))) == {"customer_name"}

    def test_person_names_are_read_from_a_saved_record(self):
        one = filled(seed=3)
        saved = json.loads(json.dumps(record(one)))
        name = saved["details"]["guest_name"]

        assert person_names(saved) == person_names(one)
        assert person_names(saved) == {
            "guest_name": {**name["value"], "full": name["text"]["en"]},
        }
        assert set(person_names(json.loads(json.dumps(record(filled("lost-property")))))) == {
            "visitor_name"
        }

    def test_a_record_without_a_name_has_no_person(self):
        saved = json.loads(json.dumps(record(filled(seed=3))))
        del saved["details"]["guest_name"]

        assert person_names(saved) == {}

    def test_a_detail_shared_by_both_roles_is_one_value(self):
        one = filled(seed=3)
        left = {
            d["key"]: d["text"]
            for d in half(card(FRONT_DESK), one, "A", allow_unchecked=True)["details"]
        }
        right = {
            d["key"]: d["text"]
            for d in half(card(FRONT_DESK), one, "B", allow_unchecked=True)["details"]
        }

        assert set(SHARED) <= set(left) & set(right)
        assert left["nights"] == right["nights"]
        day = dt.date.fromisoformat(one.details["checkout_day"].value)
        assert (
            left["checkout_day"]
            == f"{WEEKDAYS['en'][day.weekday()]}, {MONTHS['en'][day.month - 1]} {day.day}"
        )
        assert (
            right["checkout_day"]
            == f"{WEEKDAYS['es'][day.weekday()]}, {day.day} de {MONTHS['es'][day.month - 1]}"
        )
