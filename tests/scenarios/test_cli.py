"""The command line: validate, fill, show a half, prepare a session and build the preview."""

import datetime as dt
import json

import pytest

from scenarios.__main__ import main
from scenarios.details import fill, person_names, record
from scenarios.view import half
from tests.scenarios.support import card, changed, dump, write

TODAY = dt.date(2026, 12, 22)
ROLES = ("A", "B")


def run(*argv):
    return main(list(argv))


class TestValidate:
    def test_the_committed_cards_pass(self, capsys):
        assert run("validate") == 0

        assert capsys.readouterr().out == "OK: 3 cards checked against card.schema.json\n"

    def test_one_card_passes(self, capsys, tmp_path):
        path = write(tmp_path, "one.yml", dump(card()))

        assert run("validate", str(path)) == 0

        assert capsys.readouterr().out == "OK: 1 card checked against card.schema.json\n"

    def test_a_bad_card_fails_and_names_the_problem(self, capsys, tmp_path):
        broken = card()
        broken["roles"]["A"]["language"] = "fr"
        path = write(tmp_path, "bad.yml", dump(broken))

        assert run("validate", str(path)) == 1

        err = capsys.readouterr().err
        assert "$.roles.A.language: 'fr' is not one of ['en', 'es']" in err
        assert "1 problem found" in err

    def test_a_missing_file_fails(self, capsys, tmp_path):
        assert run("validate", str(tmp_path / "absent.yml")) == 1

        assert "cannot be read" in capsys.readouterr().err


class TestFill:
    def test_fill_prints_the_record(self, capsys):
        assert run("fill", "pharmacy-pickup", "--seed", "3", "--today", "2026-12-22") == 0

        data = json.loads(capsys.readouterr().out)
        assert data["card"] == "pharmacy-pickup"
        assert set(data["details"]) == set(card("pharmacy-pickup")["details"])

    def test_the_printed_record_gives_the_names_it_used(self, capsys):
        assert run("fill", "pharmacy-pickup", "--seed", "3", "--today", "2026-12-22") == 0

        saved = json.loads(capsys.readouterr().out)
        name = saved["details"]["customer_name"]
        assert person_names(saved) == {
            "customer_name": {**name["value"], "full": name["text"]["en"]}
        }

    def test_an_unknown_card_fails(self, capsys):
        assert run("fill", "no-such-card", "--seed", "3") == 1

        assert "no card with id 'no-such-card'" in capsys.readouterr().err

    def test_a_date_that_is_not_a_day_is_a_usage_error(self, capsys):
        with pytest.raises(SystemExit) as caught:
            run("fill", "pharmacy-pickup", "--seed", "3", "--today", "2026-13-40")

        assert caught.value.code == 2


class TestHalf:
    def test_half_prints_one_roles_view(self, capsys):
        argv = ["half", "front-desk-checkin", "--role", "A", "--seed", "3", "--allow-unchecked"]

        assert run(*argv) == 0

        view = json.loads(capsys.readouterr().out)
        assert (view["role"], view["language"]) == ("A", "en")
        assert "booking_ref" in {detail["key"] for detail in view["details"]}
        assert "room_number" not in {detail["key"] for detail in view["details"]}

    def test_an_example_card_needs_the_flag(self, capsys):
        assert run("half", "front-desk-checkin", "--role", "A", "--seed", "3") == 1

        assert "example" in capsys.readouterr().err


class TestCardFile:
    def test_fill_and_half_read_a_card_by_id_or_by_file(self, capsys, tmp_path):
        path = write(tmp_path, "one.yml", dump(card("lost-property")))

        for name in ("lost-property", str(path)):
            assert run("fill", name, "--seed", "3") == 0
            assert json.loads(capsys.readouterr().out)["card"] == "lost-property"

            assert run("half", name, "--role", "A", "--seed", "3", "--allow-unchecked") == 0
            assert json.loads(capsys.readouterr().out)["card"] == "lost-property"

    def test_an_invalid_card_file_fails_with_its_problems(self, capsys, tmp_path):
        broken = changed(card(), (("roles", "A"), "language", "fr"))
        path = write(tmp_path, "bad.yml", dump(broken))

        assert run("session", str(path), "--seed", "3") == 1

        assert "$.roles.A.language: 'fr' is not one of ['en', 'es']" in capsys.readouterr().err


class TestSession:
    def test_session_prints_one_fill_and_each_roles_half_of_it(self, capsys):
        source = card("pharmacy-pickup")

        assert (
            run(
                "session",
                "pharmacy-pickup",
                "--seed",
                "3",
                "--today",
                "2026-12-22",
                "--allow-unchecked",
            )
            == 0
        )

        data = json.loads(capsys.readouterr().out)
        assert (data["card"], data["version"], data["status"]) == ("pharmacy-pickup", 1, "example")
        assert data["languages"] == {"A": "en", "B": "es"}
        one = fill(source, seed=3, today=TODAY)
        assert data["fill"] == record(one)
        for role in ROLES:
            assert data["halves"][role] == half(source, one, role, allow_unchecked=True)

    def test_a_detail_both_roles_share_reads_the_same_and_a_private_one_is_on_one_half(
        self, capsys
    ):
        assert (
            run(
                "session",
                "pharmacy-pickup",
                "--seed",
                "3",
                "--today",
                "2026-12-22",
                "--allow-unchecked",
            )
            == 0
        )

        halves = json.loads(capsys.readouterr().out)["halves"]
        shown = {
            role: {detail["key"]: detail["text"] for detail in halves[role]["details"]}
            for role in ROLES
        }
        assert shown["A"]["customer_name"] == shown["B"]["customer_name"]
        assert "prescription_number" in shown["A"] and "prescription_number" not in shown["B"]
        assert {"ready_time", "pharmacy_phone"} <= set(shown["B"])
        assert not {"ready_time", "pharmacy_phone"} & set(shown["A"])

    def test_an_example_card_needs_the_flag(self, capsys):
        assert run("session", "pharmacy-pickup", "--seed", "3") == 1

        err = capsys.readouterr()
        assert "example" in err.err
        assert err.out == ""


class TestPreview:
    def test_preview_builds_into_the_given_directory(self, capsys, tmp_path):
        out = tmp_path / "site"

        assert run("preview", "--out", str(out), "--seed", "11", "--today", "2026-12-22") == 0

        assert (out / "index.html").is_file()
        assert (out / "pharmacy-pickup" / "a.html").is_file()
        assert str(out / "index.html") in capsys.readouterr().out
