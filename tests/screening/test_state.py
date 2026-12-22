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
    Partner,
    SessionState,
    StateError,
    digest,
    flag_id,
    load_state,
    now,
    parse_flag_id,
    save_state,
    to_json,
)
from tests.screening.support import read_json, write_json

STAMP = "2026-12-22T15:00:00Z"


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


def state(*flags, partners=None):
    return SessionState(
        "SE0001",
        STAMP,
        {"SG0001": {"transcript": digest("private field text")}},
        list(flags),
        "abc",
        None,
        partners or {},
    )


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


class TestRecord:
    def test_a_record_survives_its_file(self, tmp_path):
        original = state(
            flag(disposition=CLEARED),
            flag("name", MASKED, segment="SG0002", field="translation", index=1),
            flag("email", DROPPED, segment="SG0002", index=2),
            partners={"SG0002": Partner(OFFSET, "R0007", STAMP, offset=0.5)},
        )
        original.flags[0].by, original.flags[0].at = "R0007", STAMP

        path = save_state(original, tmp_path / "state" / "SE0001.json")
        loaded = load_state(path)

        assert loaded == original
        assert read_json(path)["version"] == 2
        assert "private field text" not in path.read_text(encoding="utf-8")

    def test_a_file_of_another_session_is_refused(self, tmp_path):
        with pytest.raises(StateError, match="wrong session"):
            load_state(write_json(tmp_path / "SE0002.json", to_json(state())))

    @pytest.mark.parametrize(
        "breaks",
        [
            lambda data: data.update(version=3),
            lambda data: data["flags"][0].update(disposition="forgotten"),
            lambda data: data["flags"][0].update(id="SE0001/SG0002/transcript#0"),
            lambda data: data["partners"].update(SG0001={"mode": "maybe"}),
            lambda data: data.pop("fields"),
            lambda data: data["fields"].update(SG0001={"transcript": 7}),
            lambda data: data.update(fill=17),
        ],
    )
    def test_a_malformed_record_is_refused(self, tmp_path, breaks):
        data = to_json(state(flag(CLEARED)))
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


class TestPartnerSpan:
    def test_no_pickup_gives_no_span(self):
        assert Partner(NO_PICKUP).span(1.0, 2.0) is None

    def test_an_offset_moves_the_segment_interval(self):
        assert Partner(OFFSET, offset=0.5).span(1.0, 2.0) == (1.5, 2.5)

    def test_a_verified_interval_is_given_as_it_is(self):
        assert Partner(INTERVAL, start=1.25, end=2.75).span(1.0, 2.0) == (1.25, 2.75)
