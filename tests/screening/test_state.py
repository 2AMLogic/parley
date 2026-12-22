"""The private review record: flag ids, the file it is kept in, and what keeps a flag unresolved."""

import os
import stat
import threading

import pytest

from screening import state as state_module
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
    StateBusy,
    StateError,
    digest,
    flag_id,
    from_json,
    hold_id,
    load_state,
    lock_path,
    locked,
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


class TestIdsAreGivenOnce:
    """An id names one match for good: a field never gives a number out twice."""

    def test_a_field_numbers_its_flags_from_where_it_left_off(self):
        record = state()

        assert [record.next_index("SG0001", "transcript") for _ in range(3)] == [0, 1, 2]
        assert record.next_index("SG0001", "translation") == 0
        assert record.issued == {"SG0001": {"transcript": 3, "translation": 1}}

    def test_the_flags_a_record_holds_are_counted(self):
        record = state(flag(index=4), flag(segment="SG0002", field="translation", index=0))

        assert record.issued == {"SG0001": {"transcript": 5}, "SG0002": {"translation": 1}}
        assert record.next_index("SG0001", "transcript") == 5

    def test_the_count_survives_the_file_when_the_flags_are_gone(self, tmp_path):
        record = state()
        record.next_index("SG0001", "transcript")
        record.next_index("SG0009", "translation")

        loaded = load_state(save_state(record, tmp_path / "SE0001.json"))

        assert loaded.flags == [] and loaded.issued == record.issued
        assert loaded.next_index("SG0001", "transcript") == 1

    def test_a_record_from_before_ids_were_counted_starts_after_its_flags(self):
        data = to_json(state(flag(index=1), places={"SG0001": HEARD}))
        del data["issued"]

        loaded = from_json({**data, "version": 3}, "SE0001")

        assert loaded.issued == {"SG0001": {"transcript": 2}}

    def test_an_id_that_was_given_and_is_gone_was_replaced(self):
        record = state(flag(index=1))

        assert record.replaced("SE0001/SG0001/transcript#0")
        assert not record.replaced("SE0001/SG0001/transcript#1")  # still a flag
        assert not record.replaced("SE0001/SG0001/transcript#2")  # never given
        assert not record.replaced("SE0001/SG0001/translation#0")
        assert not record.replaced("SE0001/SG0001/audio#0")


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
        assert read_json(path)["version"] == 5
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
            lambda data: data.update(version=6),
            lambda data: data.pop("id_prefix"),
            lambda data: data.update(id_prefix="unknown"),
            lambda data: data.pop("issued"),
            lambda data: data.update(issued=[]),
            lambda data: data["issued"].update(SG0001=3),
            lambda data: data["issued"].update(SG0001={"transcript": -1}),
            lambda data: data["issued"].update(SG0001={"transcript": True}),
            lambda data: data["issued"].update(SG0001={"name": 1}),
            lambda data: data["flags"].append(dict(data["flags"][0])),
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


class TestSave:
    """A record is replaced in one step, or not at all."""

    def test_a_save_leaves_the_record_and_nothing_else(self, tmp_path):
        path = save_state(state(flag()), tmp_path / "state" / "SE0001.json")
        save_state(state(flag(disposition=CLEARED)), path)

        assert [found.name for found in path.parent.iterdir()] == ["SE0001.json"]
        assert load_state(path).flags[0].disposition == CLEARED

    def test_a_save_that_fails_leaves_the_record_as_it_was(self, tmp_path, monkeypatch):
        path = save_state(state(flag()), tmp_path / "SE0001.json")
        before = path.read_bytes()

        def refuse(source, target):
            raise OSError("no room")

        monkeypatch.setattr(state_module.os, "replace", refuse)

        with pytest.raises(OSError, match="no room"):
            save_state(state(flag(disposition=CLEARED)), path)

        assert path.read_bytes() == before
        assert [found.name for found in tmp_path.iterdir()] == ["SE0001.json"]

    @pytest.mark.skipif(os.name != "posix", reason="permission bits")
    @pytest.mark.parametrize("existing_mode", [None, 0o600, 0o640])
    def test_save_starts_private_and_preserves_existing_permissions(
        self, tmp_path, monkeypatch, existing_mode
    ):
        path = tmp_path / "SE0001.json"
        if existing_mode is not None:
            path.touch()
            path.chmod(existing_mode)
        fdopen = os.fdopen
        modes = []

        def mode_before_write(fd, *args, **kwargs):
            modes.append(stat.S_IMODE(os.fstat(fd).st_mode))
            return fdopen(fd, *args, **kwargs)

        monkeypatch.setattr(state_module.os, "fdopen", mode_before_write)
        original_umask = os.umask(0o022)
        try:
            save_state(state(flag()), path)
        finally:
            os.umask(original_umask)
        assert modes == [0o600]
        assert stat.S_IMODE(path.stat().st_mode) == (
            0o600 if existing_mode is None else existing_mode
        )


class TestLock:
    """One command at a time reads, changes and saves a session's record."""

    def test_a_second_holder_waits_then_gives_up_and_the_lock_comes_free(self, tmp_path):
        path = tmp_path / "state" / "SE0001.json"

        with locked(path):
            with pytest.raises(StateBusy, match="SE0001: another command is changing"):
                with locked(path, wait=0.1):
                    pytest.fail("two holders at once")
        with locked(path, wait=0):
            pass

        assert lock_path(path) == tmp_path / "state" / "SE0001.lock"
        assert not path.exists()

    def test_each_session_has_its_own_lock(self, tmp_path):
        with locked(tmp_path / "SE0001.json"), locked(tmp_path / "SE0002.json", wait=0):
            pass

    def test_a_block_that_fails_lets_go_of_the_lock(self, tmp_path):
        path = tmp_path / "SE0001.json"

        with pytest.raises(RuntimeError):
            with locked(path):
                raise RuntimeError("stopped")

        with locked(path, wait=0):
            pass

    def test_a_waiting_holder_gets_the_lock_when_the_first_lets_go(self, tmp_path):
        path = tmp_path / "SE0001.json"
        order = []
        holding, release = threading.Event(), threading.Event()

        def first():
            with locked(path):
                holding.set()
                release.wait(10)
                order.append("first")

        def second():
            with locked(path, wait=10):
                order.append("second")

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        threads[0].start()
        assert holding.wait(10)
        threads[1].start()
        threads[1].join(0.3)
        assert threads[1].is_alive() and order == []
        release.set()
        for thread in threads:
            thread.join(10)

        assert order == ["first", "second"]

    def test_a_lock_that_cannot_be_opened_is_a_problem_with_the_record(self, tmp_path):
        (tmp_path / "state").write_text("a file where the directory should be", encoding="utf-8")

        with pytest.raises(StateError, match="the lock cannot be opened"):
            with locked(tmp_path / "state" / "SE0001.json"):
                pytest.fail("held a lock that does not exist")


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
