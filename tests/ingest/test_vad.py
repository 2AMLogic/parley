"""The detector finds speech-like sound, ignores noise, and cuts it into bounded segments."""

import tracemalloc

import numpy as np
import pytest

from ingest import vad
from tests.ingest.support import TOLERANCE, voice

RATE = 16000


def noise(seconds, level, seed=3):
    return np.random.default_rng(seed).normal(0, level, round(seconds * RATE))


def spans(samples):
    return vad.detect(np.asarray(samples, dtype=np.float32)).spans


class TestFeatures:
    def test_a_track_is_padded_without_a_wider_copy_of_it(self, monkeypatch):
        monkeypatch.setattr(vad, "_BLOCK", 64)  # so the track outweighs the transforms
        samples = np.zeros(60 * RATE, dtype=np.float32)

        tracemalloc.start()
        try:
            vad.features(samples)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert peak < 2 * samples.nbytes  # one padded float32 copy, and the work on each block

    def test_the_type_and_layout_of_the_samples_do_not_matter(self):
        wide = voice(1.003, RATE, [(0.2, 0.8)])
        plain = wide.astype(np.float32)
        strided = np.repeat(plain, 2)[::2]

        expected = vad.features(plain)

        assert expected[0].shape == (101,)  # the last 10 ms is only partly filled
        for samples in (wide, strided):
            np.testing.assert_array_equal(vad.features(samples), expected)


class TestDetect:
    def test_it_finds_each_stretch_of_speech(self):
        active = [(1.0, 2.5), (4.0, 4.6), (7.2, 9.0)]

        found = spans(voice(10.0, RATE, active))

        assert len(found) == len(active)
        for (start, end), (active_from, active_to) in zip(found, active, strict=True):
            assert start == pytest.approx(active_from, abs=TOLERANCE)
            assert end == pytest.approx(active_to, abs=TOLERANCE)

    def test_speech_is_found_over_a_noisy_room(self):
        found = spans(voice(6.0, RATE, [(1.0, 3.0)], level=0.1, noise=0.01))

        assert len(found) == 1
        assert found[0] == pytest.approx((1.0, 3.0), abs=TOLERANCE)

    def test_steady_noise_is_not_speech(self):
        assert spans(noise(10.0, 0.01)) == []

    def test_a_loud_burst_of_noise_is_not_speech(self):
        hiss = noise(6.0, 0.0003)
        hiss[2 * RATE : 3 * RATE] += noise(1.0, 0.1, seed=4)

        assert spans(hiss) == []

    def test_digital_silence_is_not_speech(self):
        assert spans(np.zeros(3 * RATE)) == []

    def test_a_blip_is_dropped(self):
        assert spans(voice(4.0, RATE, [(2.0, 2.04)])) == []

    def test_a_short_word_is_kept(self):
        found = spans(voice(4.0, RATE, [(2.0, 2.2)]))

        assert len(found) == 1

    def test_a_short_pause_stays_inside_its_segment(self):
        assert len(spans(voice(6.0, RATE, [(1.0, 2.0), (2.2, 3.0)]))) == 1

    def test_a_longer_pause_ends_the_segment(self):
        assert len(spans(voice(6.0, RATE, [(1.0, 2.0), (2.6, 3.0)]))) == 2

    def test_segments_are_ordered_apart_and_inside_the_track(self):
        samples = voice(5.003, RATE, [(0.0, 1.0), (1.5, 2.5), (4.2, 5.003)])

        found = spans(samples)

        assert found[0][0] == 0.0
        assert found[-1][1] == 5.003
        for (_, end), (start, _) in zip(found, found[1:], strict=False):
            assert end < start

    def test_a_long_stretch_is_cut_into_segments_of_at_most_30_seconds(self):
        found = spans(voice(90.0, RATE, [(1.0, 69.0)], pitch=400.0))

        assert len(found) >= 3
        assert found[0][0] == pytest.approx(1.0, abs=TOLERANCE)
        assert found[-1][1] == pytest.approx(69.0, abs=TOLERANCE)
        for start, end in found[:-1]:
            assert vad.MAX_SEGMENT_SECONDS / 2 <= end - start <= vad.MAX_SEGMENT_SECONDS
        assert found[-1][1] - found[-1][0] <= vad.MAX_SEGMENT_SECONDS
        for (_, end), (start, _) in zip(found, found[1:], strict=False):
            assert end == start

    def test_the_cut_falls_where_the_track_is_quietest(self):
        # One stretch of 40 s with a 200 ms pause in it, too short to end a segment by itself.
        first, second = spans(voice(60.0, RATE, [(1.0, 22.0), (22.2, 41.0)], pitch=400.0))

        assert first[1] == second[0] == pytest.approx(22.1, abs=0.1)

    def test_the_envelope_has_one_value_per_10_ms(self):
        activity = vad.detect(np.asarray(voice(2.0, RATE, [(0.5, 1.5)]), dtype=np.float32))

        assert activity.envelope.shape == (200,)
        assert activity.envelope[100] > 100 * activity.envelope[10]
