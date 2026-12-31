"""Decisions reach the release copy: text is masked or gone, speech is silenced or cut."""

import json
import random
import wave
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import screening.apply
from schema.check import check_manifests
from screening import audio
from screening.apply import MASK, apply_release, plan_problems, plan_session, render_session
from screening.audio import cut_samples, moved
from screening.release import check_release
from screening.screen import screen_session
from screening.state import CLEARED, DROPPED, EXCLUDED, MASKED, NO_PICKUP, load_state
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
    settle,
    state_path,
    write_json,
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
NO_SESSION = "no session is left to publish; a release needs at least one"


def spoken(sid, track, start, end, flagged=False):
    """A segment spec at ``start`` to ``end``, with a phone number in it when ``flagged``."""
    said = ("Call me at 555-0164.", "Llámame al 555-0164.")
    return {
        "id": sid,
        "track": track,
        "language": "en" if track == "T0001" else "es",
        "start": start,
        "end": end,
        "text": said[track == "T0002"] if flagged else "Great, see you on Monday.",
        "translation": said[track == "T0001"] if flagged else "Perfecto, nos vemos el lunes.",
    }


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


class TestDropAtAFractionOfASample:
    """At 44.1 kHz a millisecond is 44.1 samples, so most times fall between two samples."""

    RATES = (44100, 48000)

    def dropped(self, tmp_path, specs):
        originals, _, candidate, problems = build(
            tmp_path,
            session(specs=specs, rates=self.RATES),
            decide=lambda state: resolve(state, DROPPED, partner=NO_PICKUP),
        )
        assert problems == []
        assert check_manifests([at(candidate, ("manifest.json",))]).problems == []
        return originals, read_json(at(candidate, ("sessions", "SE0001.json")))

    def test_two_segments_that_met_still_meet_after_a_cut(self, tmp_path):
        _, new = self.dropped(
            tmp_path,
            (
                spoken("SG0001", "T0001", 0.5, 1.501, flagged=True),
                spoken("SG0002", "T0001", 2.0, 3.011),
                spoken("SG0003", "T0001", 3.011, 4.0),
            ),
        )

        assert times(new) == [(0.998, 2.009), (2.009, 2.998)]
        assert durations(new) == [4.998, 6.5]

    def test_the_segments_on_each_side_of_a_cut_meet_at_it(self, tmp_path):
        originals, new = self.dropped(
            tmp_path,
            (
                spoken("SG0001", "T0001", 0.2, 1.0),
                spoken("SG0002", "T0001", 1.0, 2.001, flagged=True),
                spoken("SG0003", "T0001", 2.001, 3.0),
            ),
        )

        assert times(new) == [(0.2, 1.0), (1.0, 1.998)]
        own, _ = read_audio(at(tmp_path / "candidate", OWN))
        orig, _ = read_audio(at(originals, OWN))
        assert np.array_equal(own, np.concatenate([orig[:44100], orig[88245:]]))
        assert durations(new)[0] <= len(own) / 44100

    def test_two_drops_that_met_are_cut_as_one(self, tmp_path):
        originals, new = self.dropped(
            tmp_path,
            (
                spoken("SG0001", "T0001", 1.0, 2.001, flagged=True),
                spoken("SG0002", "T0001", 2.001, 3.0, flagged=True),
                spoken("SG0003", "T0001", 3.0, 4.0),
            ),
        )

        assert times(new) == [(1.0, 2.0)]
        assert durations(new) == [4.0, 6.5]
        own, _ = read_audio(at(tmp_path / "candidate", OWN))
        orig, _ = read_audio(at(originals, OWN))
        assert np.array_equal(own, np.concatenate([orig[:44100], orig[132300:]]))

    @pytest.mark.parametrize("rate", [16000, 22050, 44100, 48000])
    @pytest.mark.parametrize("length_ms", [2000, 2001, 2005])
    def test_no_time_overtakes_another_or_points_past_the_audio(self, rate, length_ms):
        cuts = [(0.101, 0.257), (0.257, 0.3), (0.511, 0.512), (1.003, 1.9)]
        length = length_ms * rate // 1000  # the whole samples a track of this duration holds
        spans = cut_samples(cuts, rate, length)
        left = length - sum(b - a for a, b in spans)

        new = [moved(ms / 1000, spans, rate, length) for ms in range(length_ms + 1)]

        assert new == sorted(new) and new[0] == 0.0
        assert new[-1] <= left / rate < new[-1] + 0.001
        assert all(
            moved(end, spans, rate, length) == moved(start, spans, rate, length)
            for start, end in cuts
        )

    @pytest.mark.parametrize("rate", [16000, 22050, 44100, 48000, 96000])
    def test_whatever_is_dropped_the_record_is_a_valid_dataset_or_the_drops_are_reported(
        self, tmp_path, rate
    ):
        """Checked by the dataset's own validator, over short segments that meet or nearly do."""
        draw = random.Random(rate)
        for trial in range(60):
            at_ms, specs = draw.choice([0, 3]), []
            for index in range(draw.randint(2, 8)):
                length = draw.choice([1, 2, 3, 37, 101, 500])
                flagged = draw.random() < 0.4
                specs.append(
                    spoken(
                        f"SG{index + 1:04d}",
                        "T0001",
                        at_ms / 1000,
                        (at_ms + length) / 1000,
                        flagged,
                    )
                )
                at_ms += length + draw.choice([0, 0, 1, 13])
            specs.append(spoken("SG0099", "T0002", 0.0, 0.5))
            record = session(specs=specs, durations=((at_ms + draw.choice([0, 1, 7])) / 1000, 1.0))
            record["tracks"][0]["sample_rate"] = rate
            state = resolve(screen_session(record, kept()), DROPPED, partner=NO_PICKUP)
            plan = plan_session(record, state)
            root = write_release(tmp_path / str(trial), [])
            write_json(root / "sessions" / "SE0001.json", render_session(record, plan))
            listed = {key: record[key] for key in ("id", "split", "licence", "provenance")}
            manifest = read_json(root / "manifest.json")
            manifest["items"] = [listed | {"path": "sessions/SE0001.json"}]
            write_json(root / "manifest.json", manifest)

            reported = plan_problems(record, state, plan, {})
            invalid = check_manifests([root / "manifest.json"]).problems

            assert bool(reported) == bool(invalid), (specs, reported, invalid)


class TestNothingLeft:
    def test_a_track_cut_to_nothing_is_reported_and_the_drop_stands(self, tmp_path):
        specs = (
            spoken("SG0001", "T0002", 0.0, 5.5, flagged=True),
            spoken("SG0002", "T0001", 3.5, 5.0),
        )

        _, states, candidate, problems = build(
            tmp_path,
            session(specs=specs, durations=(6.0, 5.5)),
            decide=lambda state: resolve(state, DROPPED, partner=NO_PICKUP),
        )

        assert problems == [
            "SE0001: the drops leave no audio on track T0002, so no valid session is left to "
            "publish",
            f"{candidate}: {NO_SESSION}",
        ]
        assert not at(candidate, ("sessions",)).exists() and not at(candidate, ("audio",)).exists()
        assert load_state(states / "SE0001.json").dropped() == {"SG0001"}

    def test_a_segment_the_cut_leaves_no_time_is_reported(self, tmp_path):
        specs = (
            spoken("SG0001", "T0001", 1.0, 2.001, flagged=True),
            spoken("SG0002", "T0001", 2.001, 2.002),
            spoken("SG0003", "T0001", 2.002, 3.0, flagged=True),
            spoken("SG0004", "T0001", 4.0, 5.0),
        )

        _, _, _, problems = build(
            tmp_path,
            session(specs=specs, rates=(44100, 48000)),
            decide=lambda state: resolve(state, DROPPED, partner=NO_PICKUP),
        )

        assert problems[0] == "SE0001/SG0002: the drops leave it no valid time on track T0001"


EIGHT_BIT = {"T0001": "PCM_S8", "T0002": "PCM_U8"}


class TestEightBitTracks:
    """Signed 8-bit samples in FLAC and unsigned ones in WAV are released as they were recorded."""

    @pytest.mark.parametrize(("name", "subtype"), [("a.flac", "PCM_S8"), ("a.wav", "PCM_U8")])
    def test_every_value_survives_being_read_and_written_back(self, tmp_path, name, subtype):
        every = np.tile(np.arange(-128, 128, dtype=np.int16) * 256, 3)
        sf.write(str(tmp_path / name), every, 8000, subtype=subtype)

        samples, rate, found = audio.read(tmp_path / name)
        audio.write(tmp_path / "out" / name, samples, rate, found)

        assert found == subtype and np.array_equal(samples, every)
        assert sf.info(str(tmp_path / "out" / name)).subtype == subtype
        assert np.array_equal(audio.read(tmp_path / "out" / name)[0], every)

    def test_a_mask_silences_its_spans_and_keeps_every_other_sample(self, tmp_path):
        originals, states, candidate, problems = build(
            tmp_path,
            session(),
            decide=lambda state: resolve(state, MASKED, partner=PICKUP),
            subtypes=EIGHT_BIT,
        )

        assert problems == []
        assert [item["id"] for item in read_json(candidate / "manifest.json")["items"]] == [
            "SE0001"
        ]
        for parts, interval, subtype in ((OWN, OWN_SPAN, "PCM_S8"), (OTHER, OTHER_SPAN, "PCM_U8")):
            assert sf.info(str(at(originals, parts))).subtype == subtype
            assert sf.info(str(at(candidate, parts))).subtype == subtype
            out, rate = read_audio(at(candidate, parts))
            orig, _ = read_audio(at(originals, parts))
            assert len(out) == len(orig)
            assert np.count_nonzero(span(orig, rate, interval))
            assert not np.count_nonzero(span(out, rate, interval))
            assert np.array_equal(outside(out, rate, [interval]), outside(orig, rate, [interval]))
        with wave.open(str(at(candidate, OTHER))) as unsigned:
            rate, width = unsigned.getframerate(), unsigned.getsampwidth()
            raw = unsigned.readframes(unsigned.getnframes())
        assert width == 1  # one byte to a sample, whose silence is the middle value
        assert set(span(raw, rate, OTHER_SPAN)) == {128}
        assert check_manifests([at(candidate, ("manifest.json",))]).problems == []
        assert check_release(candidate, originals, states) == []

    def test_a_drop_cuts_the_speech_out_and_keeps_the_encoding(self, tmp_path):
        originals, states, candidate, problems = build(
            tmp_path,
            session(),
            decide=lambda state: resolve(state, DROPPED, partner=PICKUP),
            subtypes=EIGHT_BIT,
        )

        assert problems == []
        own, rate = read_audio(at(candidate, OWN))
        orig, _ = read_audio(at(originals, OWN))
        assert sf.info(str(at(candidate, OWN))).subtype == "PCM_S8"
        assert np.array_equal(
            own, np.concatenate([orig[: int(0.5 * rate)], orig[int(2.5 * rate) :]])
        )
        other, other_rate = read_audio(at(candidate, OTHER))
        orig_other, _ = read_audio(at(originals, OTHER))
        assert sf.info(str(at(candidate, OTHER))).subtype == "PCM_U8"
        assert not np.count_nonzero(span(other, other_rate, OTHER_SPAN))
        assert np.array_equal(
            outside(other, other_rate, [OTHER_SPAN]), outside(orig_other, other_rate, [OTHER_SPAN])
        )
        assert check_manifests([at(candidate, ("manifest.json",))]).problems == []
        assert check_release(candidate, originals, states) == []


@pytest.mark.parametrize(("subtype", "silence"), [("ALAW", 8), ("ULAW", 0)])
@pytest.mark.parametrize(
    ("record", "disposition", "interval"),
    [
        (session(), MASKED, OTHER_SPAN),
        (session(), DROPPED, OTHER_SPAN),
        (session(specs=TRANSLATION_ONLY), MASKED, (3.5, 5.0)),
    ],
)
def test_companded_wav_silence_is_checked_in_decoded_samples(
    tmp_path, subtype, silence, record, disposition, interval
):
    originals, states, candidate, problems = build(
        tmp_path,
        record,
        decide=lambda state: resolve(state, disposition, partner=PICKUP),
        subtypes={"T0002": subtype},
    )
    assert problems == []
    path = at(candidate, OTHER)
    out, rate = read_audio(path)
    orig, _ = read_audio(at(originals, OTHER))
    assert np.all(span(out, rate, interval) == silence)
    assert np.array_equal(outside(out, rate, [interval]), outside(orig, rate, [interval]))
    assert check_release(candidate, originals, states) == []

    mismatch = ["candidate/audio/SE0001/T0002.wav: differs from the screened audio"]
    sf.write(str(path), out, rate, subtype="PCM_16")
    assert check_release(candidate, originals, states) == mismatch
    for index in (0, int(interval[0] * rate)):
        altered = out.copy()
        altered[index] = 1000
        sf.write(str(path), altered, rate, subtype=subtype)
        assert check_release(candidate, originals, states) == mismatch


class TestExclude:
    def test_confirmed_personal_data_leaves_the_whole_session_out(self, tmp_path):
        sessions = [session(), session("SE0002")]
        originals = write_release(tmp_path / "originals", sessions)
        states = tmp_path / "state"
        for record, disposition in zip(sessions, (EXCLUDED, CLEARED), strict=True):
            state = resolve(screen_session(record, kept()), disposition)
            save_state(state, state_path(states, record["id"]))
        candidate = tmp_path / "candidate"

        assert apply_release(originals, states, candidate) == []

        assert [item["id"] for item in read_json(at(candidate, ("manifest.json",)))["items"]] == [
            "SE0002"
        ]
        assert not at(candidate, ("sessions", "SE0001.json")).exists()
        assert not at(candidate, ("audio", "SE0001")).exists()
        assert at(candidate, ("speakers", "S0001.json")).is_file()
        assert check_manifests([at(candidate, ("manifest.json",))]).problems == []

    def test_excluding_the_only_session_leaves_no_release_and_the_exclusion_stands(self, tmp_path):
        _, states, candidate, problems = build(
            tmp_path, session(), decide=lambda state: resolve(state, EXCLUDED)
        )

        assert problems == [f"{candidate}: {NO_SESSION}"]
        assert read_json(at(candidate, ("manifest.json",)))["items"] == []
        assert not at(candidate, ("sessions",)).exists() and not at(candidate, ("audio",)).exists()
        assert load_state(states / "SE0001.json").exclusion is not None


class TestHeldDecision:
    """A mask whose segment an edit removed is silenced where the reviewer decided on it."""

    def held(self, tmp_path, disposition):
        record = session()
        originals, states, _, _ = build(
            tmp_path, record, decide=lambda state: resolve(state, MASKED, partner=PICKUP)
        )
        edited = changed(record, (("segments",), record["segments"][1:]))
        write_json(originals / "sessions" / "SE0001.json", edited)
        path = states / "SE0001.json"
        state = screen_session(edited, kept(), load_state(path))
        save_state(settle(state, disposition) if disposition else state, path)
        return originals, edited, apply_release(originals, states, tmp_path / "rebuilt")

    def test_until_it_is_settled_the_session_is_not_written(self, tmp_path):
        _, _, problems = self.held(tmp_path, None)

        assert problems == [
            "SE0001/SG0001/audio#0: a mask of T0001 0.5–2.5 is no longer carried by a flag; "
            "settle it as masked or cleared",
            f"{tmp_path / 'rebuilt'}: {NO_SESSION}",
        ]
        assert not at(tmp_path / "rebuilt", ("audio",)).exists()

    def test_settled_as_a_mask_it_silences_both_tracks_where_the_speech_was(self, tmp_path):
        originals, edited, problems = self.held(tmp_path, MASKED)

        assert problems == []
        assert read_json(at(tmp_path / "rebuilt", ("sessions", "SE0001.json"))) == edited
        for parts, interval in ((OWN, OWN_SPAN), (OTHER, OTHER_SPAN)):
            out, rate = read_audio(at(tmp_path / "rebuilt", parts))
            orig, _ = read_audio(at(originals, parts))
            assert np.count_nonzero(span(orig, rate, interval))
            assert not np.count_nonzero(span(out, rate, interval))
            assert np.array_equal(outside(out, rate, [interval]), outside(orig, rate, [interval]))

    def test_cleared_it_leaves_the_audio_as_it_was(self, tmp_path):
        originals, _, problems = self.held(tmp_path, CLEARED)

        assert problems == []
        for parts in (OWN, OTHER):
            assert np.array_equal(
                read_audio(at(tmp_path / "rebuilt", parts))[0], read_audio(at(originals, parts))[0]
            )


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

        assert len(problems) == 2 and "SE0001.json" in problems[0]
        assert problems[1] == f"{tmp_path / 'candidate'}: {NO_SESSION}"
        assert read_json(at(tmp_path / "candidate", ("manifest.json",)))["items"] == []

    def test_a_missing_audio_file_is_a_problem(self, tmp_path):
        originals = write_release(tmp_path / "originals", [session()])
        at(originals, OWN).unlink()
        save_state(
            resolve(screen_session(session(), kept()), CLEARED),
            state_path(tmp_path / "state", "SE0001"),
        )

        problems = apply_release(originals, tmp_path / "state", tmp_path / "candidate")

        assert len(problems) == 2 and "T0001.flac" in problems[0]
        assert problems[1] == f"{tmp_path / 'candidate'}: {NO_SESSION}"


def test_nothing_is_at_the_output_until_its_manifest_is_written(tmp_path, monkeypatch):
    originals = write_release(tmp_path / "originals", [session()])
    candidate = tmp_path / "candidate"
    render, seen = screening.apply.render_track, []

    def rendering(*args):
        # Another program, such as the payout export, has no directory to write into.
        seen.append(candidate.exists())
        return render(*args)

    monkeypatch.setattr(screening.apply, "render_track", rendering)

    assert apply_release(originals, tmp_path / "state", candidate) == []

    assert seen and not any(seen)
    assert (candidate / "manifest.json").is_file()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["candidate", "originals"]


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
