"""A role's half shows its own language, goal, rules and permitted details, and nothing else."""

import datetime as dt
import json

import pytest

from scenarios.card import DRAFT, EXAMPLE, PRODUCTION, validate
from scenarios.details import fill
from scenarios.view import UncheckedCardError, half
from tests.scenarios.support import EXAMPLE_IDS, card, changed

TODAY = dt.date(2026, 12, 22)
ROLES = ("A", "B")
PRIVATE = {
    "front-desk-checkin": {"A": ["booking_ref", "phone"], "B": ["room_number", "rate"]},
    "lost-property": {
        "A": ["contact_phone", "home_address"],
        "B": ["report_number", "storage_room"],
    },
    "pharmacy-pickup": {"A": ["prescription_number"], "B": ["ready_time", "pharmacy_phone"]},
}
WRITER, CHECKER = "R0001", "R0002"


def shown(card_id, seed=3):
    """A card, its fill, and both halves."""
    source = card(card_id)
    one = fill(source, seed=seed, today=TODAY)
    return source, one, {role: half(source, one, role, allow_unchecked=True) for role in ROLES}


class TestHalf:
    @pytest.mark.parametrize("card_id", EXAMPLE_IDS)
    @pytest.mark.parametrize("role", ROLES)
    def test_it_shows_the_roles_own_language_goal_constraints_and_details(self, card_id, role):
        source, one, halves = shown(card_id)
        spec = source["roles"][role]
        view = halves[role]

        assert (view["card"], view["version"], view["role"], view["status"]) == (
            card_id,
            1,
            role,
            EXAMPLE,
        )
        assert view["language"] == spec["language"]
        assert [detail["key"] for detail in view["details"]] == spec["details"]
        for detail in view["details"]:
            declared = source["details"][detail["key"]]
            assert detail["label"] == declared["label"][spec["language"]]
            assert detail["text"] == one.details[detail["key"]].text[spec["language"]]

    @pytest.mark.parametrize("card_id", EXAMPLE_IDS)
    @pytest.mark.parametrize("role", ROLES)
    def test_no_brace_is_left_in_what_a_role_reads(self, card_id, role):
        _, _, halves = shown(card_id)
        view = halves[role]
        read = [view["goal"], *view["constraints"]]
        read += [text for detail in view["details"] for text in (detail["label"], detail["text"])]

        for text in read:
            assert "{" not in text and "}" not in text, text

    def test_placeholders_are_filled_with_the_details_in_the_roles_own_language(self):
        source, one, halves = shown("front-desk-checkin")
        english = {detail["key"]: detail["text"] for detail in halves["A"]["details"]}
        spanish = {detail["key"]: detail["text"] for detail in halves["B"]["details"]}

        assert english["guest_name"] in halves["A"]["goal"]
        assert english["booking_ref"] in "\n".join(halves["A"]["constraints"])
        assert english["phone"] in "\n".join(halves["A"]["constraints"])
        assert spanish["guest_name"] in halves["B"]["goal"]
        for view in halves.values():
            assert "{" not in view["goal"]
            assert not any("{" in line for line in view["constraints"])

    def test_the_same_detail_is_read_in_each_roles_language(self):
        source, one, _ = shown("front-desk-checkin")
        for role in ROLES:
            source["roles"][role]["goal"] += " Leave on {checkout_day}."
        texts = {
            role: one.details["checkout_day"].text[source["roles"][role]["language"]]
            for role in ROLES
        }

        left = half(source, one, "A", allow_unchecked=True)
        right = half(source, one, "B", allow_unchecked=True)

        assert texts["A"] in left["goal"]
        assert texts["B"] in right["goal"]
        assert texts["A"] != texts["B"]

    @pytest.mark.parametrize("card_id", EXAMPLE_IDS)
    @pytest.mark.parametrize("role", ROLES)
    def test_the_other_roles_private_fields_are_absent(self, card_id, role):
        source, one, halves = shown(card_id)
        other = "B" if role == "A" else "A"
        view = halves[role]
        rendered = json.dumps(view, ensure_ascii=False)
        theirs = halves[other]
        private = PRIVATE[card_id][other]
        prose = [theirs["goal"], *theirs["constraints"]]
        prose += [d["label"] for d in theirs["details"] if d["key"] in private]
        language = view["language"]

        assert all(text not in rendered for text in prose), prose
        assert not set(private) & {detail["key"] for detail in view["details"]}
        shown_values = {detail["text"] for detail in view["details"]}
        for key in private:
            assert one.details[key].text[language] not in shown_values, key
            assert source["details"][key]["label"][language] not in rendered, key


class TestUncheckedCards:
    def test_an_example_card_is_refused_for_a_recorded_session(self):
        with pytest.raises(UncheckedCardError, match="example"):
            half(card(), fill(card(), seed=1, today=TODAY), "A")

    def test_a_draft_is_refused_for_a_recorded_session(self):
        draft = changed(card(), ((), "status", DRAFT), ((), "written_by", WRITER))

        with pytest.raises(UncheckedCardError, match="draft"):
            half(draft, fill(draft, seed=1, today=TODAY), "A")

    def test_allow_unchecked_shows_an_example_card(self):
        one = fill(card(), seed=1, today=TODAY)

        assert half(card(), one, "A", allow_unchecked=True)["status"] == EXAMPLE

    def test_a_production_card_needs_no_permission(self):
        produced = changed(
            card(),
            ((), "status", PRODUCTION),
            ((), "written_by", WRITER),
            ((), "checked_by", CHECKER),
        )

        view = half(produced, fill(produced, seed=1, today=TODAY), "B")

        assert view["status"] == PRODUCTION


class TestMismatches:
    @pytest.mark.parametrize(
        ("left", "right"), [("en", "es"), ("es", "en"), ("en", "en"), ("es", "es")]
    )
    def test_each_pairing_of_languages_validates(self, left, right):
        source = changed(
            card(), (("roles", "A"), "language", left), (("roles", "B"), "language", right)
        )

        assert validate(source) == []

    def test_two_roles_of_one_language_share_a_detail_in_that_language(self):
        source = changed(card(), (("roles", "B"), "language", "en"))
        one = fill(source, seed=4, today=TODAY)
        texts = [
            {
                detail["key"]: detail["text"]
                for detail in half(source, one, role, allow_unchecked=True)["details"]
            }
            for role in ROLES
        ]

        assert {half(source, one, role, allow_unchecked=True)["language"] for role in ROLES} == {
            "en"
        }
        assert texts[0]["copay"] == texts[1]["copay"]
        assert texts[0]["copay"].startswith("$")

    def test_a_fill_of_another_card_is_refused(self):
        one = fill(card("pharmacy-pickup"), seed=1, today=TODAY)

        with pytest.raises(ValueError, match="not lost-property"):
            half(card("lost-property"), one, "A", allow_unchecked=True)

    def test_a_fill_of_an_earlier_version_is_refused(self):
        source = card()
        source["version"] = 2

        with pytest.raises(ValueError, match="version 2"):
            half(source, fill(card(), seed=1, today=TODAY), "A", allow_unchecked=True)

    def test_an_unknown_role_is_refused(self):
        with pytest.raises(ValueError, match="unknown role 'C'"):
            half(card(), fill(card(), seed=1, today=TODAY), "C", allow_unchecked=True)
