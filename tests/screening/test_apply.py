"""Decisions reach the release copy: text is masked or gone, speech is silenced or cut."""

import json
from pathlib import Path

import numpy as np
import pytest

from schema.check import check_manifests
from screening.apply import MASK, apply_release
from screening.screen import screen_session
from screening.state import CLEARED, DROPPED, EXCLUDED, MASKED, NO_PICKUP
from tests.screening.support import (
    PICKUP,
    build,
    changed,
    kept,
    read_audio,
    read_json,
    resolve,
    save_state,
    session,
    state_path,
    write_release,
)

OWN = ("audio", "SE0001", "T0001.flac")
OTHER = ("audio", "SE0001", "T0002.wav")
OWN_SPAN = (0.5, 2.5)
OTHER_SPAN = (0.5 + PICKUP, 2.5 + PICKUP)
TRANSLATION_ONLY = (
    {
        "id": "SG0001",
        "track": "T0002",
        "language": "es",
        "start": 3.5,
        "end": 5.0,
        "text": "Gracias, nos vemos el lunes.",
        "translation": "Thanks, see you at 555-0164 on Monday.",
    },
)
TWO_FLAGS = changed(
    session(),
    (("segments", 2, "transcript", "text"), "Great. Ask for Marcus Thornton or call 555-0164."),
)


def at(root, parts):
    return Path(root).joinpath(*parts)


def span(data, rate, interval):
    return data[int(interval[0] * rate) : int(interval[1] * rate)]


def outside(data, rate, intervals):
    """``data`` without the samples of each interval."""
    keep = np.ones(len(data), dtype=bool)
    for start, end in intervals:
        keep[int(start * rate) : int(end * rate)] = False
    return data[keep]


def times(record):
    return [(segment["start"], segment["end"]) for segment in record["segments"]]


def durations(record):
    return [track["duration"] for track in record["tracks"]]


class TestMask:
    def test_a_mask_hides_the_text_in_both_languages_and_silences_both_tracks(self, tmp_path):
        originals, _, candidate, problems = build(
            tmp_path, session(), decide=lambda state: resolve(state, MASKED, partner=PICKUP)
        )

        assert problems == []
        segment = read_json(at(candidate, ("sessions", "SE0001.json")))["segments"][0]
        assert segment["transcript"]["text"] == segment["translation"]["text"] == MASK
        for parts, interval in ((OWN, OWN_SPAN), (OTHER, OTHER_SPAN)):
            out, rate = read_audio(at(candidate, parts))
            orig, _ = read_audio(at(originals, parts))
            assert len(out) == len(orig)
            assert np.count_nonzero(span(orig, rate, interval))
            assert not np.count_nonzero(span(out, rate, interval))
            assert np.array_equal(outside(out, rate, [interval]), outside(orig, rate, [interval]))
        new = read_json(at(candidate, ("sessions", "SE0001.json")))
        old = read_json(at(originals, ("sessions", "SE0001.json")))
        assert times(new) == times(old) and durations(new) == durations(old)

    def test_a_verified_interval_on_the_other_track_is_silenced(self, tmp_path):
        interval = (1.25, 3.25)

        _, _, candidate, _ = build(
            tmp_path, session(), decide=lambda state: resolve(state, MASKED, partner=interval)
        )

        out, rate = read_audio(at(candidate, OTHER))
        assert not np.count_nonzero(span(out, rate, interval))

    def test_without_pickup_the_other_track_is_left_alone(self, tmp_path):
        originals, _, candidate, _ = build(
            tmp_path, session(), decide=lambda state: resolve(state, MASKED, partner=NO_PICKUP)
        )

        out, _ = read_audio(at(candidate, OTHER))
        assert np.array_equal(out, read_audio(at(originals, OTHER))[0])
        own, rate = read_audio(at(candidate, OWN))
        assert not np.count_nonzero(span(own, rate, OWN_SPAN))

    def test_a_flag_in_one_language_hides_the_whole_other_text_when_it_has_no_span(self, tmp_path):
        _, _, candidate, _ = build(
            tmp_path,
            session(specs=TRANSLATION_ONLY),
            decide=lambda state: resolve(state, MASKED, partner=NO_PICKUP),
        )

        segment = read_json(at(candidate, ("sessions", "SE0001.json")))["segments"][0]
        assert segment["transcript"]["text"] == MASK
        assert segment["translation"]["text"] == "Thanks, see you at [redacted] on Monday."

    def test_two_masks_in_one_field_keep_the_rest_of_the_text(self, tmp_path):
        _, _, candidate, _ = build(
            tmp_path, TWO_FLAGS, decide=lambda state: resolve(state, MASKED, partner=NO_PICKUP)
        )

        segment = read_json(at(candidate, ("sessions", "SE0001.json")))["segments"][2]
        assert segment["transcript"]["text"] == "Great. Ask for [redacted] or call [redacted]."


class TestDrop:
    def test_a_drop_removes_the_segment_its_text_and_its_speech(self, tmp_path):
        originals, _, candidate, problems = build(
            tmp_path, session(), decide=lambda state: resolve(state, DROPPED, partner=PICKUP)
        )

        assert problems == []
        new = read_json(at(candidate, ("sessions", "SE0001.json")))
        old = read_json(at(originals, ("sessions", "SE0001.json")))
        assert [segment["id"] for segment in new["segments"]] == ["SG0002", "SG0003"]
        assert "555-0164" not in json.dumps(new, ensure_ascii=False)
        own, rate = read_audio(at(candidate, OWN))
        orig, _ = read_audio(at(originals, OWN))
        assert np.array_equal(
            own, np.concatenate([orig[: int(0.5 * rate)], orig[int(2.5 * rate) :]])
        )
        assert times(new) == [(3.5, 5.0), (1.5, 3.0)]
        assert durations(new) == [4.0, 6.5]
        other, other_rate = read_audio(at(candidate, OTHER))
        orig_other, _ = read_audio(at(originals, OTHER))
        assert len(other) == len(orig_other)
        assert not np.count_nonzero(span(other, other_rate, OTHER_SPAN))
        assert np.array_equal(
            outside(other, other_rate, [OTHER_SPAN]), outside(orig_other, other_rate, [OTHER_SPAN])
        )
        assert times(old) != times(new)

    def test_the_shifted_record_is_still_a_valid_dataset(self, tmp_path):
        _, _, candidate, _ = build(
            tmp_path, session(), decide=lambda state: resolve(state, DROPPED, partner=NO_PICKUP)
        )

        assert check_manifests([at(candidate, ("manifest.json",))]).problems == []


class TestExclude:
    def test_confirmed_personal_data_leaves_the_whole_session_out(self, tmp_path):
        _, _, candidate, problems = build(
            tmp_path, session(), decide=lambda state: resolve(state, EXCLUDED)
        )

        assert problems == []
        assert read_json(at(candidate, ("manifest.json",)))["items"] == []
        assert not at(candidate, ("sessions", "SE0001.json")).exists()
        assert not at(candidate, ("audio",)).exists()
        assert at(candidate, ("speakers", "S0001.json")).is_file()


class TestApply:
    def test_the_originals_are_not_touched(self, tmp_path):
        record = session()
        originals = write_release(tmp_path / "originals", [record])
        before = {path: path.read_bytes() for path in originals.rglob("*") if path.is_file()}
        state = resolve(screen_session(record, kept()), MASKED, partner=PICKUP)
        save_state(state, state_path(tmp_path / "state", "SE0001"))

        assert apply_release(originals, tmp_path / "state", tmp_path / "candidate") == []

        after = {path: path.read_bytes() for path in originals.rglob("*") if path.is_file()}
        assert after == before

    def test_a_session_without_a_record_is_copied_as_it_is(self, tmp_path):
        originals = write_release(tmp_path / "originals", [session()])

        assert apply_release(originals, tmp_path / "state", tmp_path / "candidate") == []

        assert read_json(at(tmp_path / "candidate", ("sessions", "SE0001.json"))) == session()
        assert np.array_equal(
            read_audio(at(tmp_path / "candidate", OWN))[0], read_audio(at(originals, OWN))[0]
        )

    def test_a_malformed_record_keeps_the_session_out_of_the_candidate(self, tmp_path):
        originals = write_release(tmp_path / "originals", [session()])
        (tmp_path / "state").mkdir()
        (tmp_path / "state" / "SE0001.json").write_text("{", encoding="utf-8")

        problems = apply_release(originals, tmp_path / "state", tmp_path / "candidate")

        assert len(problems) == 1 and "SE0001.json" in problems[0]
        assert read_json(at(tmp_path / "candidate", ("manifest.json",)))["items"] == []

    def test_a_missing_audio_file_is_a_problem(self, tmp_path):
        originals = write_release(tmp_path / "originals", [session()])
        at(originals, OWN).unlink()
        save_state(
            resolve(screen_session(session(), kept()), CLEARED),
            state_path(tmp_path / "state", "SE0001"),
        )

        problems = apply_release(originals, tmp_path / "state", tmp_path / "candidate")

        assert len(problems) == 1 and "T0001.flac" in problems[0]


@pytest.mark.parametrize(
    "destination", ["originals", "originals/out", ".", "state/out", "alias/out"]
)
def test_output_must_be_disjoint_before_any_write(tmp_path, destination):
    originals, states, _, _ = build(
        tmp_path, session(), decide=lambda s: resolve(s, MASKED, partner=PICKUP)
    )
    (tmp_path / "alias").symlink_to(originals, target_is_directory=True)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    assert "disjoint" in apply_release(originals, states, tmp_path / destination)[0]

    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before
    assert not (originals / "out").exists()
