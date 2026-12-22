"""Each quality check flags its defect and keeps the audio; a clean track is left alone."""

import numpy as np
import pytest
import soundfile as sf

from ingest import quality
from ingest.pipeline import ingest_session
from tests.ingest.support import (
    ACTIVE,
    RATES,
    SECONDS,
    T1,
    T2,
    TOLERANCE,
    flags,
    spans,
    upload,
    voice,
)

RATE = 16000
CLEAN = {
    "sample_rate": 48000,
    "clipped_runs": 0,
    "speech_seconds": 20.0,
    "longest_silence": 5.0,
    "speech_level_dbfs": -20.0,
    "partner_correlation": 0.0,
    "partner_lag": 0.0,
}


def measured(**changes):
    return quality.flags({**CLEAN, **changes})


def ingest(tmp_path, tracks):
    store = tmp_path / "store"
    return store, ingest_session(upload(tmp_path / "upload", tracks), store)


def kept(store, result, track_id, uploaded_rate):
    """The flagged track still has its original, its 16 kHz copy and its measurements."""
    track = next(track for track in result["tracks"] if track["id"] == track_id)
    original = sf.info(store / track["original"]["audio"])
    return (
        original.samplerate == uploaded_rate
        and sf.info(store / track["audio"]).samplerate == RATE
        and result["qc"]["status"] == "needs-review"
    )


def measurements(result, track_id):
    return result["qc"]["tracks"][track_id]["measurements"]


def partner_at_16k():
    """What the second speaker of the example says, at 16 kHz."""
    return voice(SECONDS[T2], RATE, ACTIVE[T2], pitch=210.0, seed=2)


def heard_late(samples, seconds, gain, length):
    """``samples`` as another microphone picks them up: ``seconds`` later and quieter."""
    heard = np.concatenate([np.zeros(round(seconds * RATE)), samples])[:length] * gain
    late = np.random.default_rng(9).normal(0, 0.0003, length)
    late[: heard.size] += heard
    return late


class TestEachCheck:
    def test_clipping(self, tmp_path):
        loud = np.clip(voice(SECONDS[T1], RATE, ACTIVE[T1], level=0.8, seed=1), -1, 1)

        store, result = ingest(tmp_path, {T1: (loud, RATE)})

        assert (flags(result, T1), flags(result, T2)) == (["clipping"], [])
        assert measurements(result, T1)["clipped_runs"] >= quality.CLIP_MIN_RUNS
        assert kept(store, result, T1, RATE)
        assert len(spans(result, T1)) == len(ACTIVE[T1])

    def test_long_silence(self, tmp_path):
        seconds = quality.LONG_SILENCE_SECONDS + 6
        quiet_after_2s = voice(seconds, RATE, ACTIVE[T1][:1], seed=1)

        store, result = ingest(tmp_path, {T1: (quiet_after_2s, RATE)})

        assert (flags(result, T1), flags(result, T2)) == (["long-silence"], [])
        assert measurements(result, T1)["longest_silence"] == pytest.approx(
            seconds - ACTIVE[T1][0][1], abs=TOLERANCE
        )
        assert kept(store, result, T1, RATE)
        assert len(spans(result, T1)) == 1

    def test_very_low_level(self, tmp_path):
        faint = voice(SECONDS[T1], RATE, ACTIVE[T1], level=0.003, noise=0.0001, seed=1)

        store, result = ingest(tmp_path, {T1: (faint, RATE)})

        assert (flags(result, T1), flags(result, T2)) == (["low-level"], [])
        assert measurements(result, T1)["speech_level_dbfs"] == pytest.approx(-51, abs=2)
        assert kept(store, result, T1, RATE)
        assert len(spans(result, T1)) == len(ACTIVE[T1])

    def test_a_sample_rate_below_16_khz(self, tmp_path):
        narrow = voice(SECONDS[T1], 8000, ACTIVE[T1], seed=1)

        store, result = ingest(tmp_path, {T1: (narrow, 8000)})

        assert (flags(result, T1), flags(result, T2)) == (["low-sample-rate"], [])
        assert measurements(result, T1)["sample_rate"] == 8000
        assert kept(store, result, T1, 8000)
        for (start, end), (active_from, active_to) in zip(
            spans(result, T1), ACTIVE[T1], strict=True
        ):
            assert start == pytest.approx(active_from, abs=TOLERANCE)
            assert end == pytest.approx(active_to, abs=TOLERANCE)

    def test_48_khz_is_a_valid_rate(self, tmp_path):
        _, result = ingest(tmp_path, {})

        assert RATES[T2] == measurements(result, T2)["sample_rate"] == 48000
        assert flags(result, T2) == []

    def test_a_second_voice_dominating_a_track(self, tmp_path):
        # The first microphone picks up the partner, 120 ms after the partner's own does,
        # and its own speaker says nothing.
        leaked = heard_late(partner_at_16k(), 0.12, 0.5, round(SECONDS[T1] * RATE))

        store, result = ingest(tmp_path, {T1: (leaked, RATE)})

        assert (flags(result, T1), flags(result, T2)) == (["second-voice"], [])
        assert measurements(result, T1)["partner_correlation"] > 0.9
        assert measurements(result, T1)["partner_lag"] == pytest.approx(0.12, abs=0.02)
        assert measurements(result, T2)["partner_lag"] == pytest.approx(-0.12, abs=0.02)
        assert kept(store, result, T1, RATE)
        ((start, end),) = spans(result, T1)
        assert start == pytest.approx(ACTIVE[T2][0][0] + 0.12, abs=TOLERANCE)
        assert end == pytest.approx(ACTIVE[T2][0][1] + 0.12, abs=TOLERANCE)

    def test_a_voice_on_both_microphones_at_once_flags_both(self, tmp_path):
        both = heard_late(partner_at_16k(), 0.0, 0.5, round(SECONDS[T1] * RATE))

        _, result = ingest(tmp_path, {T1: (both, RATE)})

        assert (flags(result, T1), flags(result, T2)) == (["second-voice"], ["second-voice"])

    def test_the_offsets_line_the_tracks_up_before_they_are_compared(self, tmp_path):
        # The leak is 120 ms late on the session clock, but the first track started 1 s late,
        # so on its own time axis the voice appears 880 ms early.
        length = round(SECONDS[T1] * RATE)
        leaked = heard_late(partner_at_16k()[round(0.88 * RATE) :], 0.0, 0.5, length)
        metadata = upload(tmp_path / "upload", {T1: (leaked, RATE)}, offsets={T1: 1.0, T2: 0.0})

        result = ingest_session(metadata, tmp_path / "store")

        assert (flags(result, T1), flags(result, T2)) == (["second-voice"], [])
        assert measurements(result, T1)["partner_lag"] == pytest.approx(0.12, abs=0.02)

    def test_a_faint_partner_under_the_speaker_s_own_voice_is_not_flagged(self, tmp_path):
        length = round(SECONDS[T1] * RATE)
        own = voice(SECONDS[T1], RATE, ACTIVE[T1], seed=1)
        mixed = own + heard_late(partner_at_16k(), 0.12, 0.05, length)

        _, result = ingest(tmp_path, {T1: (mixed, RATE)})

        assert (flags(result, T1), flags(result, T2)) == ([], [])
        assert result["qc"]["status"] == "clean"

    def test_a_track_with_no_speech_needs_review(self, tmp_path):
        nothing = voice(SECONDS[T1], RATE, [], seed=1)

        _, result = ingest(tmp_path, {T1: (nothing, RATE)})

        assert flags(result, T1) == ["long-silence", "low-level"]
        assert measurements(result, T1)["speech_seconds"] == 0
        assert spans(result, T1) == []
        assert len(spans(result, T2)) == 1


class TestThresholds:
    def test_the_result_names_the_thresholds_it_used(self, tmp_path):
        _, result = ingest(tmp_path, {})

        assert result["qc"]["thresholds"] == {
            "min_sample_rate": 16000,
            "clip_level": 0.999,
            "clip_run_samples": 3,
            "clip_min_runs": 5,
            "long_silence_seconds": 30.0,
            "low_level_dbfs": -40.0,
            "second_voice_correlation": 0.5,
            "second_voice_max_lag_seconds": 0.5,
            "alignment_tolerance_seconds": 0.05,
        }

    def test_nothing_is_flagged_on_clean_measurements(self):
        assert measured() == []

    def test_the_sample_rate_must_reach_16_khz(self):
        assert measured(sample_rate=16000) == []
        assert measured(sample_rate=15999) == ["low-sample-rate"]

    def test_a_clipped_run_is_three_full_scale_samples_in_a_row(self):
        track = np.zeros((100, 1))
        track[10:12] = 1.0  # two in a row: a peak, not a clipped run
        track[20:23] = -1.0
        track[30:40] = 0.9995
        track[50:53] = 0.998  # below full scale

        assert quality.clipped_runs(track) == 2

    def test_a_run_on_either_channel_counts(self):
        track = np.zeros((100, 2))
        track[20:23, 1] = 1.0

        assert quality.clipped_runs(track) == 1

    def test_a_run_that_touches_the_start_or_the_end_of_the_track_counts(self):
        track = np.zeros((100, 1))
        track[:3] = 1.0
        track[-3:] = -1.0

        assert quality.clipped_runs(track) == 2
        assert quality.clipped_runs(np.ones((100, 1))) == 1
        assert quality.clipped_runs(np.zeros((0, 1))) == 0

    def test_clipping_is_flagged_from_five_runs(self):
        assert measured(clipped_runs=quality.CLIP_MIN_RUNS - 1) == []
        assert measured(clipped_runs=quality.CLIP_MIN_RUNS) == ["clipping"]

    def test_silence_is_long_beyond_30_seconds(self):
        assert measured(longest_silence=quality.LONG_SILENCE_SECONDS) == []
        assert measured(longest_silence=quality.LONG_SILENCE_SECONDS + 0.01) == ["long-silence"]

    def test_the_longest_silence_counts_the_start_and_the_end_of_the_track(self):
        assert quality.longest_silence([(4.0, 5.0), (8.0, 9.0)], 10.0) == 4.0
        assert quality.longest_silence([(1.0, 2.0), (4.0, 5.0)], 10.0) == 5.0
        assert quality.longest_silence([(1.0, 2.0), (5.5, 9.0)], 10.0) == 3.5
        assert quality.longest_silence([], 10.0) == 10.0

    def test_the_level_is_low_below_minus_40_dbfs(self):
        assert measured(speech_level_dbfs=quality.LOW_LEVEL_DBFS) == []
        assert measured(speech_level_dbfs=quality.LOW_LEVEL_DBFS - 0.1) == ["low-level"]

    def test_the_level_is_that_of_the_speech_not_of_the_pauses(self):
        samples = np.zeros(4 * RATE)
        samples[RATE : 2 * RATE] = 0.1 * np.sqrt(2) * np.sin(np.arange(RATE))

        assert quality.level_dbfs(samples, RATE, [(1.0, 2.0)]) == pytest.approx(-20, abs=0.1)
        assert quality.level_dbfs(samples, RATE, []) == pytest.approx(-26, abs=0.1)
        assert quality.level_dbfs(np.zeros(RATE), RATE, []) == quality.SILENT_DBFS

    def test_a_second_voice_is_flagged_from_a_correlation_of_a_half(self):
        below = quality.SECOND_VOICE_CORRELATION - 0.01

        assert measured(partner_correlation=below, partner_lag=0.1) == []
        assert measured(partner_correlation=0.5, partner_lag=0.1) == ["second-voice"]

    def test_only_the_microphone_that_hears_the_voice_second_is_flagged(self):
        tolerance = quality.ALIGNMENT_TOLERANCE_SECONDS

        assert measured(partner_correlation=0.9, partner_lag=-tolerance) == ["second-voice"]
        assert measured(partner_correlation=0.9, partner_lag=-tolerance - 0.01) == []

    def test_a_delay_is_searched_for_up_to_half_a_second(self):
        loudness = np.abs(np.random.default_rng(5).normal(size=3000))  # 30 s, a value per 10 ms

        def late(frames):
            return np.concatenate([np.zeros(frames), loudness])[: loudness.size]

        assert quality.partner_match(late(40), loudness, 0) == (pytest.approx(1.0, abs=0.01), 0.4)
        assert quality.partner_match(loudness, late(40), 0) == (pytest.approx(1.0, abs=0.01), -0.4)
        beyond, _ = quality.partner_match(late(70), loudness, 0)
        assert beyond < quality.SECOND_VOICE_CORRELATION

    def test_tracks_that_share_under_a_second_are_not_compared(self):
        loudness = np.abs(np.random.default_rng(5).normal(size=3000))

        assert quality.partner_match(loudness, loudness, 2990) == (0.0, 0.0)

    def test_every_flag_can_be_raised_at_once_in_one_order(self):
        every = measured(
            sample_rate=8000,
            clipped_runs=50,
            longest_silence=60.0,
            speech_level_dbfs=-60.0,
            partner_correlation=0.9,
        )

        assert every == list(quality.FLAGS)
        assert every == ["clipping", "long-silence", "low-level", "low-sample-rate", "second-voice"]
