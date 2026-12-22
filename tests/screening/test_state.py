"""The private review record: flag ids, the file it is kept in, and what keeps a flag unresolved."""

import pytest

from screening.state import (
    CLEARED,
    DROPPED,
    EXCLUDED,
    INTERVAL,
    MASKED,
    NO_PICKUP,
    OFFSET,
    Exclusion,
    Flag,
    Hold,
    Partner,
    Place,
    SessionState,
    StateError,
    digest,
    flag_id,
    hold_id,
    load_state,
    now,
    parse_flag_id,
    parse_hold_id,
    save_state,
    to_json,
)
from tests.screening.support import read_json, session, write_json

STAMP = "2026-12-22T15:00:00Z"
SPEC = {
    "id": "SG0001",
    "track": "T0001",
    "language": "en",
    "start": 0.5,
    "end": 2.5,
    "text": "Great, see you on Monday.",
    "translation": "Perfecto, nos vemos el lunes.",
}


def flag(category="phone", disposition=None, segment="SG0001", field="transcript", index=0):
    return Flag(
        flag_id("SE0001", segment, field, index),
        segment,
        field,
        10,
        18,
        category,
        disposition,
        None,
        None,
    )


def state(*flags, partners=None, places=None, holds=()):
    return SessionState(
        "SE0001",
        STAMP,
        {"SG0001": {"transcript": digest("private field text")}},
        list(flags),
        "abc",
        None,
        partners or {},
        places=places or {},
        holds=list(holds),
    )


HEARD = Place("T0001", 0.5, 2.5)


def hold(decision=MASKED, place=HEARD, partner=None, disposition=None, index=0):
    return Hold(hold_id("SE0001", "SG0001", index), "SG0001", decision, place, partner, disposition)


class TestFlagIds:
    def test_a_flag_id_names_its_session_segment_field_and_place(self):
        assert flag_id("SE0001", "SG0002", "translation", 3) == "SE0001/SG0002/translation#3"
        assert parse_flag_id("SE0001/SG0002/translation#3") == (
            "SE0001",
            "SG0002",
            "translation",
            3,
        )

    @pytest.mark.parametrize(
        "value", ["SE0001", "SE0001/SG0001/transcript", "SE0001/SG0002/name#0", "flag"]
    )
    def test_anything_else_is_not_a_flag_id(self, value):
        with pytest.raises(ValueError, match="not a flag id"):
            parse_flag_id(value)

    def test_a_held_decision_is_named_after_its_segment(self):
        assert hold_id("SE0001", "SG0002", 1) == "SE0001/SG0002/audio#1"
        assert parse_hold_id("SE0001/SG0002/audio#1") == ("SE0001", "SG0002", 1)
        with pytest.raises(ValueError, match="not a held decision"):
            parse_hold_id("SE0001/SG0002/transcript#1")


class TestRecord:
    def test_a_record_survives_its_file(self, tmp_path):
        original = state(
            flag(disposition=CLEARED),
            flag("name", MASKED, segment="SG0002", field="translation", index=1),
            flag("email", DROPPED, segment="SG0002", index=2),
            partners={"SG0002": Partner(OFFSET, "R0007", STAMP, offset=0.5)},
            places={"SG0001": HEARD, "SG0002": Place("T0002", 3.5, 5.0)},
            holds=[
                hold(DROPPED, partner=Partner(INTERVAL, "R0007", STAMP, start=1.0, end=3.0)),
                hold(place=None, disposition=CLEARED, index=1),
            ],
        )
        original.flags[0].by, original.flags[0].at = "R0007", STAMP

        path = save_state(original, tmp_path / "state" / "SE0001.json")
        loaded = load_state(path)

        assert loaded == original
        assert read_json(path)["version"] == 3
        assert "private field text" not in path.read_text(encoding="utf-8")

    def test_a_record_from_before_intervals_were_kept_reads_without_them(self, tmp_path):
        data = to_json(state(flag(disposition=MASKED), places={"SG0001": HEARD}, holds=[hold()]))
        del data["places"], data["holds"]

        loaded = load_state(write_json(tmp_path / "SE0001.json", {**data, "version": 2}))

        assert loaded.places == {} and loaded.holds == []
        assert loaded.flags[0].disposition == MASKED

    def test_a_file_of_another_session_is_refused(self, tmp_path):
        with pytest.raises(StateError, match="wrong session"):
            load_state(write_json(tmp_path / "SE0002.json", to_json(state())))

    @pytest.mark.parametrize(
        "breaks",
        [
            lambda data: data.update(version=4),
            lambda data: data.pop("places"),
            lambda data: data["places"].update(SG0001={"track": "T0001", "start": "soon"}),
            lambda data: data.pop("holds"),
            lambda data: data["holds"].append("SE0001/SG0001/audio#0"),
            lambda data: data["holds"][0].update(id="SE0001/SG0002/audio#0"),
            lambda data: data["holds"][0].update(decision="cleared"),
            lambda data: data["holds"][0].update(disposition="dropped"),
            lambda data: data["holds"][0].pop("place"),
            lambda data: data["holds"].append(dict(data["holds"][0])),
            lambda data: data["flags"][0].update(disposition="forgotten"),
            lambda data: data["flags"][0].update(id="SE0001/SG0002/transcript#0"),
            lambda data: data["partners"].update(SG0001={"mode": "maybe"}),
            lambda data: data.pop("fields"),
            lambda data: data["fields"].update(SG0001={"transcript": 7}),
            lambda data: data.update(fill=17),
        ],
    )
    def test_a_malformed_record_is_refused(self, tmp_path, breaks):
        data = to_json(state(flag(CLEARED), places={"SG0001": HEARD}, holds=[hold()]))
        data["partners"] = {}
        breaks(data)

        with pytest.raises(StateError):
            load_state(write_json(tmp_path / "SE0001.json", data))

    def test_a_record_that_is_not_json_is_refused(self, tmp_path):
        path = tmp_path / "SE0001.json"
        path.write_text("{not json", encoding="utf-8")

        with pytest.raises(StateError, match="not valid JSON"):
            load_state(path)

    def test_now_is_utc(self):
        assert now().endswith("Z") and "T" in now()


class TestUnresolved:
    def test_a_flag_without_a_disposition_is_open(self):
        assert state(flag()).unresolved() == [(flag(), "open flag (phone)")]

    def test_a_cleared_flag_is_resolved(self):
        assert state(flag(disposition=CLEARED)).unresolved() == []

    @pytest.mark.parametrize("disposition", [MASKED, DROPPED])
    def test_a_mask_or_a_drop_needs_the_other_track(self, disposition):
        problems = state(flag(disposition=disposition)).unresolved()

        assert len(problems) == 1
        assert (
            problems[0][1]
            == f"{disposition}, but where the speech sits on the other track is unknown"
        )

    @pytest.mark.parametrize("mode", [NO_PICKUP, OFFSET, INTERVAL])
    @pytest.mark.parametrize("disposition", [MASKED, DROPPED])
    def test_a_mask_or_a_drop_is_resolved_once_the_other_track_is_known(self, disposition, mode):
        resolved = state(
            flag(disposition=disposition), partners={"SG0001": Partner(mode, "R0007", STAMP)}
        )

        assert resolved.unresolved({}) == []
        if mode != NO_PICKUP:
            assert "not been verified" in resolved.unresolved()[0][1]

    def test_a_dropped_segment_resolves_its_other_flags(self):
        dropped = state(
            flag(disposition=DROPPED),
            flag("name", None, index=1),
            flag("name", MASKED, index=2),
            partners={"SG0001": Partner(NO_PICKUP, "R0007", STAMP)},
        )
        pending = state(flag(disposition=DROPPED), flag("name", None, index=1))

        assert dropped.unresolved() == []
        assert [f.id for f, _ in pending.unresolved()] == [flag(disposition=DROPPED).id]

    def test_an_excluded_session_resolves_every_flag(self):
        excluded = state(
            flag(disposition=EXCLUDED), flag("name"), flag("email", MASKED, segment="SG0002")
        )

        assert excluded.excluded == Exclusion(None, None)
        assert excluded.unresolved() == []


class TestPlaces:
    def test_a_segment_where_it_was_screened_has_not_moved(self):
        screened = state(places={"SG0001": HEARD})

        assert screened.moved(session(specs=[SPEC])) == {}

    @pytest.mark.parametrize(
        "change", [{"track": "T0002"}, {"start": 0.6}, {"end": 2.4}, {"start": 3.0, "end": 5.0}]
    )
    def test_a_segment_with_another_track_or_other_times_has_moved(self, change):
        screened = state(places={"SG0001": HEARD})

        assert screened.moved(session(specs=[SPEC | change])) == {"SG0001": "moved since screening"}

    def test_a_segment_gone_from_the_record_was_removed(self):
        screened = state(places={"SG0001": HEARD})

        assert screened.moved(session(specs=[SPEC | {"id": "SG0002"}])) == {
            "SG0001": "removed since screening"
        }

    def test_a_record_that_kept_no_interval_cannot_place_its_segment(self):
        assert state().moved(session(specs=[SPEC])) == {
            "SG0001": "its track and interval were not recorded when it was screened"
        }


class TestHeld:
    def test_a_held_decision_nobody_settled_is_outstanding(self):
        waiting = state(holds=[hold(), hold(DROPPED, place=None, index=1)])

        assert [why for _, why in waiting.outstanding()] == [
            "a mask of T0001 0.5–2.5 is no longer carried by a flag; settle it as masked or "
            "cleared",
            "a drop with no recorded interval: clear it after checking both tracks or exclude "
            "the recording",
        ]

    def test_a_saved_mask_without_a_place_cannot_silence_the_held_speech(self):
        missing = hold(disposition=MASKED, place=None, partner=Partner(NO_PICKUP))
        assert state(holds=[missing]).outstanding({}) == [
            (missing, f"{missing}: clear it after checking both tracks or exclude the recording")
        ]

    def test_a_cleared_one_is_settled(self):
        assert state(holds=[hold(disposition=CLEARED)]).outstanding() == []

    def test_one_settled_as_a_mask_needs_the_other_track_and_a_verified_interval(self):
        there = Partner(OFFSET, "R0007", STAMP, offset=0.5)
        unknown = state(holds=[hold(disposition=MASKED)])
        known = state(holds=[hold(disposition=MASKED, partner=there)])
        quiet = state(holds=[hold(disposition=MASKED, partner=Partner(NO_PICKUP))])

        assert unknown.outstanding({})[0][1] == (
            "masked, but where the speech sits on the other track is unknown"
        )
        assert "not been verified" in known.outstanding()[0][1]
        assert known.outstanding({}) == [] and quiet.outstanding() == []
        assert known.outstanding({known.holds[0].id: "too long"}) == [(known.holds[0], "too long")]

    @pytest.mark.parametrize("disposition", [MASKED, DROPPED])
    @pytest.mark.parametrize("over", [HEARD, Place("T0001", 0.25, 3.0)])
    def test_a_mask_or_a_drop_over_the_whole_interval_covers_it(self, disposition, over):
        again = state(
            flag(disposition=disposition),
            partners={"SG0001": Partner(NO_PICKUP)},
            places={"SG0001": over},
            holds=[hold(DROPPED, partner=Partner(NO_PICKUP))],
        )

        assert again.covered(again.holds[0]) and again.outstanding() == []

    @pytest.mark.parametrize(
        ("disposition", "over"),
        [
            (CLEARED, HEARD),
            (None, HEARD),
            (MASKED, Place("T0001", 0.75, 2.5)),
            (MASKED, Place("T0001", 0.5, 2.25)),
            (MASKED, Place("T0002", 0.5, 2.5)),
        ],
    )
    def test_anything_less_leaves_it_outstanding(self, disposition, over):
        partly = state(
            flag(disposition=disposition),
            places={"SG0001": over},
            partners={"SG0001": Partner(NO_PICKUP)},
            holds=[hold()],
        )

        assert not partly.covered(partly.holds[0]) and len(partly.outstanding()) == 1

    @pytest.mark.parametrize("segment", ["SG0001", "SG0002"])
    def test_one_without_an_interval_requires_explicit_review(self, segment):
        current = state(
            flag(disposition=MASKED, segment=segment),
            places={segment: HEARD},
            partners={segment: Partner(NO_PICKUP)},
            holds=[hold(place=None)],
        )

        assert not current.covered(current.holds[0])

    def test_an_excluded_session_has_nothing_outstanding(self):
        assert state(flag(disposition=EXCLUDED), holds=[hold()]).outstanding() == []

    def test_one_settled_by_excluding_excludes_the_recording(self):
        assert state(holds=[hold(disposition=EXCLUDED)]).excluded == Exclusion(None, None)


class TestPartnerSpan:
    def test_no_pickup_gives_no_span(self):
        assert Partner(NO_PICKUP).span(1.0, 2.0) is None

    def test_an_offset_moves_the_segment_interval(self):
        assert Partner(OFFSET, offset=0.5).span(1.0, 2.0) == (1.5, 2.5)

    def test_a_verified_interval_is_given_as_it_is(self):
        assert Partner(INTERVAL, start=1.25, end=2.75).span(1.0, 2.0) == (1.25, 2.75)
