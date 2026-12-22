"""Both text fields are screened with the card's names allowed, and again only where changed."""

import pytest

from screening.patterns import allowed_names
from screening.screen import load_fill, screen_release, screen_session
from screening.state import (
    CLEARED,
    DROPPED,
    MASKED,
    NO_PICKUP,
    Place,
    digest,
    from_json,
    to_json,
)
from tests.screening.support import (
    PICKUP,
    changed,
    kept,
    other_track,
    read_json,
    resolve,
    session,
    settle,
    texts,
    write_fills,
    write_json,
    write_release,
)

TRANSLATION_ONLY = (
    {
        "id": "SG0001",
        "track": "T0002",
        "language": "es",
        "start": 0.5,
        "end": 2.5,
        "text": "Gracias, nos vemos el lunes.",
        "translation": "Thanks, see you at 555-0164 on Monday.",
    },
)


def spans(record, state):
    """``(segment, field, category, matched text)`` of every flag, read from the record."""
    return [
        (f.segment, f.field, f.category, texts(record)[f.segment][f.field][f.start : f.end])
        for f in state.flags
    ]


class TestScreenSession:
    def test_both_text_fields_are_screened_with_the_cards_names_allowed(self):
        record = session()

        state = screen_session(record, kept())

        assert spans(record, state) == [
            ("SG0001", "transcript", "phone", "555-0164"),
            ("SG0001", "translation", "phone", "555-0164"),
        ]
        assert [f.id for f in state.flags] == [
            "SE0001/SG0001/transcript#0",
            "SE0001/SG0001/translation#0",
        ]
        assert state.fill is not None and state.fill_problem is None
        assert state.screened_at.endswith("Z")

    def test_a_match_in_the_translation_alone_is_flagged_there(self):
        record = session(specs=TRANSLATION_ONLY)

        state = screen_session(record, kept())

        assert spans(record, state) == [("SG0001", "translation", "phone", "555-0164")]

    def test_without_the_saved_fill_the_names_are_not_screened_and_the_session_stays_pending(self):
        record = session()

        state = screen_session(
            record, None, fill_problem="SE0001.json is not among the saved fills"
        )

        assert ("SG0001", "transcript", "name", "Ethan Salazar") in spans(record, state)
        assert state.fill is None
        assert state.fill_problem == "SE0001.json is not among the saved fills"

    def test_a_name_from_another_fill_is_flagged(self):
        record = session()
        record["segments"][0]["transcript"]["text"] = "Hi, I'm Ethan Ibarra."
        record["segments"][0]["translation"]["text"] = "Hola, soy Ethan Ibarra."

        state = screen_session(record, kept())

        assert [flag for flag in spans(record, state) if flag[2] == "name"] == [
            ("SG0001", "transcript", "name", "Ethan Ibarra"),
            ("SG0001", "translation", "name", "Ethan Ibarra"),
        ]

    def test_every_segment_is_recorded_where_it_sits(self):
        state = screen_session(session(), kept())

        assert state.places == {
            "SG0001": Place("T0001", 0.5, 2.5),
            "SG0002": Place("T0002", 3.5, 5.0),
            "SG0003": Place("T0001", 3.5, 5.0),
        }
        assert state.holds == []

    def test_every_text_field_has_a_digest_of_its_text(self):
        record = session()

        state = screen_session(record, kept())

        assert state.fields == {
            seg: {field: digest(text) for field, text in by_field.items()}
            for seg, by_field in texts(record).items()
        }

    def test_the_matched_text_is_written_nowhere_in_the_record(self, tmp_path):
        record = session()
        record["segments"][0]["transcript"]["text"] = (
            "Hi, I'm Marcus Thornton. My email is marcus.thornton@example.invalid."
        )

        screen_release(
            write_release(tmp_path / "originals", [record]),
            tmp_path / "state",
            write_fills(tmp_path, {"SE0001": kept()}),
        )

        written = (tmp_path / "state" / "SE0001.json").read_text(encoding="utf-8")

        assert "Marcus Thornton" not in written and "example.invalid" not in written
        assert '"category": "email"' in written


class TestRescreen:
    def test_an_unchanged_field_keeps_its_flags_and_dispositions(self):
        record = session()
        first = screen_session(record, kept())
        first.flags[0].disposition = CLEARED
        first.flags[1].disposition = MASKED

        second = screen_session(record, kept(), first)

        assert second.flags == first.flags
        assert second.screened_at >= first.screened_at

    def test_an_edited_field_is_screened_afresh_and_loses_its_dispositions(self):
        record = session()
        first = screen_session(record, kept())
        for flag in first.flags:
            flag.disposition = CLEARED
        record["segments"][0]["translation"]["text"] = (
            "Hola, soy Ethan Salazar. Mi correo es ethan.salazar@example.invalid."
        )

        second = screen_session(record, kept(), first)

        assert [(f.field, f.disposition) for f in second.flags_of("SG0001", "transcript")] == [
            ("transcript", CLEARED)
        ]
        assert spans(record, second)[1:] == [
            ("SG0001", "translation", "email", "ethan.salazar@example.invalid")
        ]
        assert second.flags_of("SG0001", "translation")[0].disposition is None

    def test_a_changed_fill_screens_every_field_afresh(self):
        record = session()
        first = screen_session(record, kept())
        first.flags[0].disposition = CLEARED

        second = screen_session(record, kept(seed=4), first)

        assert second.fill != first.fill
        assert all(flag.disposition is None for flag in second.flags)
        assert spans(record, second) == [
            ("SG0001", "transcript", "name", "Ethan Salazar"),
            ("SG0001", "transcript", "phone", "555-0164"),
            ("SG0001", "translation", "name", "Ethan Salazar"),
            ("SG0001", "translation", "phone", "555-0164"),
        ]

    def test_a_segment_removed_from_the_record_loses_its_flags(self):
        record = session()
        first = screen_session(record, kept())

        second = screen_session(
            changed(record, (("segments",), record["segments"][1:])), kept(), first
        )

        assert second.flags == []
        assert "SG0001" not in second.fields


HEARD = Place("T0001", 0.5, 2.5)
NO_NUMBER = (
    (("segments", 0, "transcript", "text"), "Hi, I'm Ethan Salazar. Call me if you need me."),
    (("segments", 0, "translation", "text"), "Hola, soy Ethan Salazar. Llámame si me necesitas."),
)
MOVES = {
    "removed": lambda record: changed(record, (("segments",), record["segments"][1:])),
    "retimed": lambda record: changed(
        record, (("segments", 0, "start"), 0.75), (("segments", 0, "end"), 2.25)
    ),
    "on the other track": lambda record: changed(
        record, (("segments", 0, "track"), "T0002"), (("segments", 0, "speaker"), "S0002")
    ),
}


def held(state):
    """``(id, decision, place, disposition)`` of every held decision of ``state``."""
    return [(hold.id, hold.decision, hold.place, hold.disposition) for hold in state.holds]


class TestDecisionsStayWithTheSpeech:
    """A mask or a drop is about speech in the recording, which an edit to the record leaves."""

    @pytest.mark.parametrize("decision", [MASKED, DROPPED])
    @pytest.mark.parametrize("move", MOVES)
    def test_a_decision_on_a_segment_that_was_removed_or_moved_is_held(self, decision, move):
        record = session()
        first = resolve(screen_session(record, kept()), decision, partner=PICKUP)

        second = screen_session(MOVES[move](record), kept(), first)

        assert held(second) == [("SE0001/SG0001/audio#0", decision, HEARD, None)]
        assert second.holds[0].partner == other_track(PICKUP)
        assert second.decision("SG0001") is None and second.partners == {}
        assert len(second.outstanding()) == 1

    @pytest.mark.parametrize("move", ["retimed", "on the other track"])
    def test_a_moved_segment_keeps_its_cleared_flags_and_reopens_the_others(self, move):
        record = session()
        first = screen_session(record, kept())
        resolve(first, CLEARED, flags=first.flags[:1])
        resolve(first, MASKED, flags=first.flags[1:], partner=NO_PICKUP)

        second = screen_session(MOVES[move](record), kept(), first)

        assert [(f.disposition, f.by, f.at) for f in second.flags] == [
            (CLEARED, first.flags[0].by, first.flags[0].at),
            (None, None, None),
        ]

    def test_a_decision_whose_flags_an_edit_removed_is_held_where_it_was(self):
        record = session()
        first = resolve(screen_session(record, kept()), MASKED, partner=PICKUP)

        second = screen_session(changed(record, *NO_NUMBER), kept(), first)

        assert second.flags == []
        assert held(second) == [("SE0001/SG0001/audio#0", MASKED, HEARD, None)]
        assert second.partners == first.partners

    def test_a_drop_is_not_carried_by_the_mask_an_edit_left(self):
        record = session()
        first = screen_session(record, kept())
        resolve(first, DROPPED, flags=first.flags[:1], partner=NO_PICKUP)
        resolve(first, MASKED, flags=first.flags[1:])

        second = screen_session(changed(record, NO_NUMBER[0]), kept(), first)

        assert second.decision("SG0001") == MASKED
        assert held(second) == [("SE0001/SG0001/audio#0", DROPPED, HEARD, None)]

    def test_a_changed_fill_holds_every_mask_and_drop(self):
        record = session()
        first = resolve(screen_session(record, kept()), MASKED, partner=NO_PICKUP)

        second = screen_session(record, kept(seed=4), first)

        assert all(flag.disposition is None for flag in second.flags)
        assert held(second) == [("SE0001/SG0001/audio#0", MASKED, HEARD, None)]

    def test_a_decision_that_is_still_on_its_flag_is_not_held(self):
        record = session()
        first = resolve(screen_session(record, kept()), MASKED, partner=PICKUP)
        edited = changed(record, (("segments", 1, "transcript", "text"), "Muchas gracias."))

        second = screen_session(edited, kept(), first)

        assert second.holds == [] and second.flags == first.flags
        assert second.partners == first.partners

    def test_a_cleared_or_an_open_flag_is_no_decision_to_hold(self):
        record = session()
        first = screen_session(record, kept())
        resolve(first, CLEARED, flags=first.flags[:1])

        second = screen_session(MOVES["removed"](record), kept(), first)

        assert second.holds == []

    def test_a_settled_decision_stays_settled_and_keeps_its_name(self):
        record = session()
        first = resolve(screen_session(record, kept()), MASKED, partner=PICKUP)
        second = settle(screen_session(MOVES["removed"](record), kept(), first), MASKED)

        third = screen_session(MOVES["removed"](record), kept(), second)

        assert third.holds == second.holds
        assert held(third) == [("SE0001/SG0001/audio#0", MASKED, HEARD, MASKED)]

    def test_a_second_decision_on_the_same_segment_gets_the_next_name(self):
        record = session()
        first = resolve(screen_session(record, kept()), MASKED, partner=NO_PICKUP)
        retimed = MOVES["retimed"](record)
        second = settle(screen_session(retimed, kept(), first), CLEARED)
        resolve(second, DROPPED, partner=NO_PICKUP)

        third = screen_session(MOVES["removed"](record), kept(), second)

        assert held(third) == [
            ("SE0001/SG0001/audio#0", MASKED, HEARD, CLEARED),
            ("SE0001/SG0001/audio#1", DROPPED, Place("T0001", 0.75, 2.25), None),
        ]

    def test_a_covered_decision_is_remembered_across_screens(self):
        record = session()
        first = resolve(screen_session(record, kept()), MASKED, partner=PICKUP)
        second = screen_session(record, kept(seed=4), first)
        resolve(second, MASKED, partner=PICKUP)
        assert second.holds and second.outstanding({}) == []

        third = screen_session(record, kept(seed=4), second)

        assert third.holds == second.holds and third.outstanding({}) == []

    def test_a_record_that_kept_no_intervals_reopens_its_masks_and_holds_them(self):
        record = session()
        old = to_json(resolve(screen_session(record, kept()), MASKED, partner=PICKUP))
        del old["places"], old["holds"]
        first = from_json({**old, "version": 2}, "SE0001")

        second = screen_session(record, kept(), first)

        assert all(flag.disposition is None for flag in second.flags)
        assert held(second) == [("SE0001/SG0001/audio#0", MASKED, None, None)]
        assert len(second.outstanding()) == 1
        assert len(resolve(second, MASKED, partner=PICKUP).outstanding({})) == 1


FIRST_ID = "SE0001/SG0001/transcript#0"
EMAIL_INSTEAD = (
    ("segments", 0, "transcript", "text"),
    "Hi, I'm Ethan Salazar. Write to ethan.salazar@example.invalid if you need me.",
)


def identified(record, state):
    """``{flag id: (category, matched text)}`` of every flag, read from the record."""
    return {
        f.id: (f.category, texts(record)[f.segment][f.field][f.start : f.end]) for f in state.flags
    }


class TestAnIdNamesOneMatch:
    """A reviewer decides by id, from a listing. The id must still mean what the listing showed."""

    def test_a_match_in_a_corrected_text_does_not_take_the_id_of_the_one_it_replaced(self):
        record = session()
        first = screen_session(record, kept())
        assert identified(record, first)[FIRST_ID] == ("phone", "555-0164")
        corrected = changed(record, EMAIL_INSTEAD)

        second = screen_session(corrected, kept(), first)

        assert identified(corrected, second) == {
            "SE0001/SG0001/transcript#1": ("email", "ethan.salazar@example.invalid"),
            "SE0001/SG0001/translation#0": ("phone", "555-0164"),
        }
        assert second.replaced(FIRST_ID)
        assert second.flags[0].disposition is None

    def test_a_text_put_back_as_it_was_is_still_a_new_screening(self):
        record = session()
        first = screen_session(record, kept())
        second = screen_session(changed(record, EMAIL_INSTEAD), kept(), first)

        third = screen_session(record, kept(), second)

        assert identified(record, third)["SE0001/SG0001/transcript#2"] == ("phone", "555-0164")
        assert third.replaced(FIRST_ID) and third.replaced("SE0001/SG0001/transcript#1")

    def test_an_unchanged_field_keeps_the_ids_it_had(self):
        record = session()
        first = screen_session(record, kept())
        edited = changed(record, (("segments", 1, "transcript", "text"), "Muchas gracias."))

        second = screen_session(edited, kept(), first)

        assert [f.id for f in second.flags] == [f.id for f in first.flags]
        assert second.issued == first.issued

    def test_a_field_that_lost_its_flags_does_not_start_again_from_the_first_id(self):
        record = session()
        first = screen_session(record, kept())
        second = screen_session(changed(record, *NO_NUMBER), kept(), first)
        assert second.flags == [] and second.replaced(FIRST_ID)

        third = screen_session(changed(record, EMAIL_INSTEAD), kept(), second)

        assert [f.id for f in third.flags] == [
            "SE0001/SG0001/transcript#1",
            "SE0001/SG0001/translation#1",
        ]

    def test_a_segment_that_comes_back_does_not_start_again_from_the_first_id(self):
        record = session()
        first = screen_session(record, kept())
        second = screen_session(MOVES["removed"](record), kept(), first)
        assert second.replaced(FIRST_ID)

        third = screen_session(record, kept(), second)

        assert [f.id for f in third.flags] == [
            "SE0001/SG0001/transcript#1",
            "SE0001/SG0001/translation#1",
        ]

    def test_a_changed_fill_gives_every_flag_a_new_id(self):
        record = session()
        first = screen_session(record, kept())

        second = screen_session(record, kept(seed=4), first)

        assert not {f.id for f in first.flags} & {f.id for f in second.flags}
        assert all(second.replaced(f.id) for f in first.flags)

    def test_a_record_from_before_ids_were_counted_gives_new_ids_after_its_flags(self):
        record = session()
        old = to_json(screen_session(record, kept()))
        del old["issued"]
        first = from_json({**old, "version": 3}, "SE0001")
        corrected = changed(record, EMAIL_INSTEAD)

        second = screen_session(corrected, kept(), first)

        assert identified(corrected, second)["SE0001/SG0001/transcript#m1"][0] == "email"
        assert second.replaced(FIRST_ID)


class TestLoadFill:
    def test_the_sessions_own_fill_is_used(self, tmp_path):
        fills = write_fills(tmp_path, {"SE0001": kept()})

        loaded, problem = load_fill(fills, session())

        assert loaded == kept() and problem is None

    @pytest.mark.parametrize("fills", [None, "empty"])
    def test_a_missing_fill_is_reported_not_guessed(self, tmp_path, fills):
        loaded, problem = load_fill(None if fills is None else tmp_path / "fills", session())

        assert loaded is None
        assert problem == (
            "no directory of saved fills was given"
            if fills is None
            else "SE0001.json is not among the saved fills"
        )

    def test_a_fill_of_another_card_is_refused(self, tmp_path):
        fills = write_fills(tmp_path, {"SE0001": kept("pharmacy-pickup")})

        loaded, problem = load_fill(fills, session())

        assert loaded is None
        assert problem == "SE0001.json is not a fill of the session's scenario 'front-desk-checkin'"

    def test_a_file_that_is_not_a_fill_is_refused(self, tmp_path):
        fills = write_fills(
            tmp_path,
            {"SE0001": {"card": "front-desk-checkin", "details": {"guest_name": {"kind": "name"}}}},
        )

        loaded, problem = load_fill(fills, session())

        assert loaded is None
        assert "does not hold a filled card record" in problem

    def test_the_allowed_names_come_from_the_fill_alone(self):
        assert allowed_names(kept()) == frozenset({"ethan", "salazar"})
        assert allowed_names(None) == frozenset()


class TestScreenRelease:
    def test_every_session_gets_a_record_and_problems_are_returned(self, tmp_path):
        good = session()
        other = changed(session("SE0002"), (("scenario_id",), "lost-property"))
        originals = write_release(tmp_path / "originals", [good, other])
        fills = write_fills(tmp_path, {"SE0001": kept()})

        assert screen_release(originals, tmp_path / "state", fills) == []

        assert read_json(tmp_path / "state" / "SE0001.json")["fill"] is not None
        assert read_json(tmp_path / "state" / "SE0002.json")["fill_problem"] is not None

    def test_a_session_without_a_fill_stays_pending_in_its_record(self, tmp_path):
        originals = write_release(tmp_path / "originals", [session()])

        screen_release(originals, tmp_path / "state", tmp_path / "fills")

        record = read_json(tmp_path / "state" / "SE0001.json")

        assert record["fill"] is None
        assert record["fill_problem"] == "SE0001.json is not among the saved fills"
        assert {flag["category"] for flag in record["flags"]} == {"name", "phone"}

    def test_only_the_named_sessions_are_screened(self, tmp_path):
        originals = write_release(
            tmp_path / "originals",
            [session(), changed(session("SE0002"), (("scenario_id",), "lost-property"))],
        )

        screen_release(
            originals,
            tmp_path / "state",
            write_fills(tmp_path, {"SE0001": kept()}),
            only=["SE0001"],
        )

        assert (tmp_path / "state" / "SE0001.json").is_file()
        assert not (tmp_path / "state" / "SE0002.json").exists()

    def test_an_unreadable_record_is_a_problem(self, tmp_path):
        originals = write_release(tmp_path / "originals", [session()])
        (tmp_path / "originals" / "sessions" / "SE0001.json").write_text("{", encoding="utf-8")

        problems = screen_release(
            originals, tmp_path / "state", write_fills(tmp_path, {"SE0001": kept()})
        )

        assert len(problems) == 1 and "SE0001.json" in problems[0]

    def test_a_segment_without_its_text_is_a_problem_and_is_not_screened(self, tmp_path):
        originals = write_release(tmp_path / "originals", [session()])
        broken = changed(session(), (("segments", 1), {"id": "SG0002", "track": "T0002"}))
        write_json(originals / "sessions" / "SE0001.json", broken)

        problems = screen_release(
            originals, tmp_path / "state", write_fills(tmp_path, {"SE0001": kept()})
        )

        assert problems == [
            f"{originals / 'sessions' / 'SE0001.json'}: is not the session record of SE0001"
        ]
        assert not (tmp_path / "state" / "SE0001.json").exists()


def test_an_unreadable_review_cannot_be_replaced_by_a_fresh_screen(tmp_path):
    originals = write_release(tmp_path / "originals", [session()])
    states = tmp_path / "state"
    states.mkdir()
    path = states / "SE0001.json"
    path.write_bytes(b"{")
    assert screen_release(originals, states)
    assert path.read_bytes() == b"{"
