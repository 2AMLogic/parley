"""A sound schema, three validating example cards, and refusal of cards that would leak or lie."""

import pytest
from jsonschema import Draft202012Validator

from scenarios.card import (
    CARDS_DIR,
    EXAMPLE,
    PRODUCTION,
    CardError,
    load_card,
    load_cards,
    load_schema,
    read_cards,
    validate,
)
from tests.scenarios.support import EXAMPLE_IDS, card, changed, dump, json_path, without, write

A = ("roles", "A")
B = ("roles", "B")
NUMBER = ("details", "items")
ROLE_B = {"language": "es", "goal": "Atiende al cliente.", "constraints": [], "details": []}
WRITER, CHECKER = "R0001", "R0002"
STRAY = "a brace that does not open or close a detail reference"
NO_REFERENCE = "takes no detail reference"

MISSING = [
    ("id", ()),
    ("version", ()),
    ("status", ()),
    ("setting", ()),
    ("details", ()),
    ("roles", ()),
    ("language", A),
    ("goal", A),
    ("constraints", A),
    ("details", A),
    ("language", B),
    ("goal", B),
    ("constraints", B),
    ("details", B),
]

REJECTED = [
    ("a language the format does not support", A, "language", "fr", "is not one of"),
    ("a language tag with a region", A, "language", "en-US", "is not one of"),
    ("an id with capitals", (), "id", "Pharmacy-Pickup", "does not match"),
    ("a third role", ("roles",), "C", ROLE_B, "Additional properties are not"),
    ("a field of its own", (), "notes", "x", "Additional properties are not"),
    ("version zero", (), "version", 0, "less than the minimum"),
    ("a status off the list", (), "status", "final", "is not one of"),
    ("a writer code of another shape", (), "written_by", "R1", "does not match"),
    ("a detail of an unknown kind", NUMBER, "kind", "reference", "'reference' is not one of"),
    (
        "a code detail with a range",
        ("details", "prescription_number"),
        "min",
        1,
        "not allowed ('min' was unexpected)",
    ),
    ("a number detail with a negative minimum", NUMBER, "min", -1, "less than the minimum"),
    ("a minimum with a decimal point", NUMBER, "min", 1.0, "1.0 is not of type 'integer'"),
    ("a maximum with a decimal point", NUMBER, "max", 3.0, "3.0 is not of type 'integer'"),
    ("a version with a decimal point", (), "version", 1.0, "1.0 is not of type 'integer'"),
    ("a detail key that cannot be a reference", ("details",), "Order-Number", {}, "does not match"),
    (
        "a label in an unsupported language",
        NUMBER,
        "label",
        {"fr": "Articles"},
        "'fr' is not one of",
    ),
    ("eleven constraints", A, "constraints", ["Habla."] * 11, "is too long"),
    (
        "a detail listed twice by one role",
        A,
        "details",
        ["customer_name", "customer_name"],
        "non-unique",
    ),
    ("a detail key of another shape", A, "details", ["Customer Name"], "does not match"),
]

# jsonschema words the refusal of an empty value differently from one release to the next:
# "is too short" before 4.21, "should be non-empty" from it. These rows name the field alone.
EMPTY = [
    ("an empty setting", (), "setting", ""),
    ("no detail at all", (), "details", {}),
    ("an empty label", (*NUMBER, "label"), "en", ""),
    ("a role's goal that is empty", A, "goal", ""),
    ("a constraint that is empty", (*A, "constraints"), 0, ""),
]

RULES = [
    pytest.param(
        ((A, "goal", "Pick it up at {ready_time}."),),
        "may not see 'ready_time'",
        id="uses a hidden detail",
    ),
    pytest.param(
        ((A, "goal", "Ask for {nothing}."),), "names no detail", id="names an undeclared detail"
    ),
    pytest.param(
        ((A, "goal", "Ask for {Guest Name}."),),
        "is not a detail reference",
        id="brace is not a reference",
    ),
    pytest.param(
        ((A, "constraints", ["Call {pharmacy_phone}."]),),
        "may not see",
        id="rule uses a hidden detail",
    ),
    pytest.param(((A, "goal", "Ask for {customer_name."),), STRAY, id="brace that is never closed"),
    pytest.param(
        ((A, "goal", "Ask for customer_name}."),), STRAY, id="brace that was never opened"
    ),
    pytest.param(
        ((A, "goal", "Ask for {{customer_name}}."),), STRAY, id="reference in two pairs of braces"
    ),
    pytest.param(
        ((A, "goal", "Ask for {customer_{items}name}."),),
        STRAY,
        id="reference inside a reference",
    ),
    pytest.param(
        ((A, "constraints", ["Give {prescription_number when asked."]),),
        STRAY,
        id="rule with a brace that is never closed",
    ),
    pytest.param(
        ((NUMBER, "label", {"en": "Items for {customer_name}", "es": "Artículos"}),),
        NO_REFERENCE,
        id="reference in a label",
    ),
    pytest.param(
        (((), "setting", "Pharmacy counter {evening}"),), NO_REFERENCE, id="brace in the setting"
    ),
    pytest.param(
        (
            (
                ("details",),
                "spare",
                {"kind": "code", "label": {"en": "Spare", "es": "Repuesto"}},
            ),
        ),
        "no role may see",
        id="detail no role may see",
    ),
    pytest.param(((NUMBER, "min", 5),), "greater than max", id="minimum above the maximum"),
    pytest.param((((), "status", PRODUCTION),), "written_by", id="production card without writers"),
    pytest.param(
        (
            ((), "status", PRODUCTION),
            ((), "written_by", WRITER),
            ((), "checked_by", WRITER),
        ),
        "another person",
        id="production card checked by its writer",
    ),
    pytest.param((((), "status", "draft"),), "written_by", id="draft without a writer"),
    pytest.param(
        (((), "status", "draft"), ((), "written_by", WRITER), ((), "checked_by", CHECKER)),
        "has not been checked",
        id="draft that names a checker",
    ),
    pytest.param(
        (((), "written_by", WRITER),), "example card is a placeholder", id="example with a writer"
    ),
    pytest.param(
        (((), "setting", "Write to someone@example.org"),),
        "email address",
        id="email address in the text",
    ),
    pytest.param(
        ((A, "goal", "Ask for the bag.\n"),),
        "begins or ends with white space",
        id="trailing line break",
    ),
    pytest.param(
        ((A, "goal", "Call the desk at 217 555 0199 before noon."),),
        "217 555 0199",
        id="phone number in the text",
    ),
]


class TestCommittedCards:
    @pytest.mark.parametrize("card_id", EXAMPLE_IDS)
    def test_each_example_card_validates(self, card_id):
        loaded = load_card(CARDS_DIR / f"{card_id}.yml")

        assert validate(loaded) == []
        assert loaded["status"] == EXAMPLE

    def test_the_three_placeholder_cards_are_the_committed_cards(self):
        loaded = load_cards()

        assert [each["id"] for each in loaded] == sorted(EXAMPLE_IDS)
        assert len({each["setting"] for each in loaded}) == 3

    def test_the_schema_is_a_sound_draft_2020_12_schema(self):
        Draft202012Validator.check_schema(load_schema())

    def test_the_repository_passes_its_own_validator(self):
        assert validate(card()) == []
        assert read_cards([CARDS_DIR]) == load_cards()


class TestMissingFields:
    @pytest.mark.parametrize(("field", "path"), MISSING)
    def test_a_missing_required_field_is_refused(self, field, path):
        problems = validate(without(card(), path, field))

        assert len(problems) == 1
        assert f"'{field}' is a required property" in problems[0]


class TestRejectedCards:
    @pytest.mark.parametrize(("why", "path", "field", "value", "fragment"), REJECTED)
    def test_the_schema_refuses_it(self, why, path, field, value, fragment):
        problems = validate(changed(card(), (path, field, value)))

        assert fragment in "\n".join(problems), why

    @pytest.mark.parametrize(("why", "path", "field", "value"), EMPTY)
    def test_the_schema_refuses_an_empty_value_at_its_field(self, why, path, field, value):
        problems = validate(changed(card(), (path, field, value)))

        assert len(problems) == 1, why
        assert problems[0].startswith(f"card: {json_path((*path, field))}: "), why

    def test_a_problem_names_the_card_and_the_field(self):
        broken = changed(card(), (A, "language", "fr"))

        assert validate(broken, "bad.yml") == [
            "bad.yml: $.roles.A.language: 'fr' is not one of ['en', 'es']"
        ]

    def test_a_detail_without_a_label_is_refused(self):
        problems = validate(without(card(), NUMBER, "label"))

        assert problems[0] == "card: $.details.items: 'label' is a required property"

    def test_a_role_that_lists_an_undeclared_detail_is_refused(self):
        problems = validate(changed(card(), (A, "details", ["customer_name", "nothing"])))

        assert "names no detail declared under details" in problems[0]

    @pytest.mark.parametrize(("mutation", "fragment"), RULES)
    def test_the_rules_refuse_it(self, request, mutation, fragment):
        problems = validate(changed(card(), *mutation))

        assert fragment in "\n".join(problems), request.node.callspec.id

    def test_a_stray_brace_is_reported_once_with_its_field(self):
        rules = ["Speak only English.", "Give {prescription_number when asked."]

        assert validate(changed(card(), (A, "constraints", rules)), "bad.yml") == [
            f"bad.yml: $.roles.A.constraints[1]: holds {STRAY}; "
            "write one key in one pair of braces, such as {guest_name}"
        ]
        assert validate(changed(card(), (B, "goal", "Atiende a {{customer_name}}."))) == [
            f"card: $.roles.B.goal: holds {STRAY}; "
            "write one key in one pair of braces, such as {guest_name}"
        ]

    def test_a_brace_in_a_label_is_reported_with_its_language(self):
        label = {"en": "Items to collect", "es": "Artículos de {customer_name}"}

        assert validate(changed(card(), (NUMBER, "label", label))) == [
            "card: $.details.items.label.es: holds a brace, and a label takes no detail "
            "reference; only a role's goal and constraints refer to a detail"
        ]

    def test_an_empty_constraints_list_is_allowed(self):
        assert validate(changed(card(), (A, "constraints", []))) == []

    def test_the_fictional_phone_range_may_appear_in_text(self):
        assert validate(changed(card(), (A, "goal", "Call the desk at 555-0199."))) == []

    def test_a_production_card_with_a_writer_and_a_checker_is_accepted(self):
        produced = changed(
            card(),
            ((), "status", PRODUCTION),
            ((), "written_by", WRITER),
            ((), "checked_by", CHECKER),
        )

        assert validate(produced) == []

    def test_a_draft_with_its_writer_is_accepted(self):
        draft = changed(card(), ((), "status", "draft"), ((), "written_by", WRITER))

        assert validate(draft) == []


class TestReadingCards:
    def test_malformed_yaml_is_refused(self, tmp_path):
        path = write(tmp_path, "broken.yml", "id: [unclosed\n")

        with pytest.raises(CardError) as caught:
            load_card(path)
        assert "not valid YAML" in str(caught.value)

    def test_an_empty_file_is_refused(self, tmp_path):
        with pytest.raises(CardError) as caught:
            load_card(write(tmp_path, "empty.yml", "\n"))
        assert "holds no card" in str(caught.value)

    def test_a_file_of_two_documents_is_refused(self, tmp_path):
        text = dump(card()) + "---\n" + dump(card("lost-property"))

        with pytest.raises(CardError) as caught:
            load_card(write(tmp_path, "two.yml", text))
        assert "holds 2 YAML documents" in str(caught.value)

    def test_a_document_that_is_not_a_mapping_is_refused(self, tmp_path):
        with pytest.raises(CardError) as caught:
            load_card(write(tmp_path, "list.yml", "- one\n- two\n"))
        assert "is not of type 'object'" in str(caught.value)

    def test_a_repeated_key_is_refused(self, tmp_path):
        with pytest.raises(CardError) as caught:
            load_card(write(tmp_path, "twice.yml", "id: a\nid: b\n"))
        assert "duplicate key" in str(caught.value)

    def test_a_missing_file_is_refused(self, tmp_path):
        with pytest.raises(CardError) as caught:
            load_card(tmp_path / "absent.yml")
        assert "cannot be read" in str(caught.value)

    def test_every_problem_is_kept(self, tmp_path):
        broken = changed(card(), (A, "language", "fr"), (B, "language", "it"))

        with pytest.raises(CardError) as caught:
            load_card(write(tmp_path, "both.yml", dump(broken)))
        assert len(caught.value.problems) == 2

    def test_read_cards_reports_a_repeated_id(self, tmp_path):
        write(tmp_path, "one.yml", dump(card()))
        write(tmp_path, "two.yml", dump(card()))

        with pytest.raises(CardError) as caught:
            read_cards([tmp_path])
        assert "card pharmacy-pickup is given by 2 files" in str(caught.value)

    def test_read_cards_takes_files_and_directories_and_sorts_by_id(self, tmp_path):
        first = write(tmp_path, "pharmacy.yml", dump(card()))
        directory = tmp_path / "more"
        write(directory, "lost.yml", dump(card("lost-property")))
        write(directory, "notes.txt", "not a card")

        loaded = read_cards([directory, first])

        assert [each["id"] for each in loaded] == ["lost-property", "pharmacy-pickup"]

    def test_read_cards_names_a_bad_file_and_goes_on(self, tmp_path):
        write(tmp_path, "bad.yml", "id: [unclosed\n")
        write(tmp_path, "good.yml", dump(card()))

        with pytest.raises(CardError) as caught:
            read_cards([tmp_path])
        assert len(caught.value.problems) == 1
        assert "bad.yml" in caught.value.problems[0]
