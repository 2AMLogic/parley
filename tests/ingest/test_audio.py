"""A track is decoded as it was uploaded, and its copy is one channel at 16 kHz."""

import numpy as np
import pytest
import soundfile as sf

from ingest import audio


def tone(frequency, rate, seconds=1.0, level=0.5):
    return level * np.sin(2 * np.pi * frequency * np.arange(round(seconds * rate)) / rate)


def rms(samples):
    return float(np.sqrt(np.mean(np.square(samples))))


class TestDecode:
    def test_it_reads_every_channel_at_the_uploaded_rate(self, tmp_path):
        stereo = np.stack([tone(440, 44100), tone(880, 44100)], axis=1)
        sf.write(tmp_path / "upload.wav", stereo, 44100, subtype="PCM_16")

        decoded = audio.decode(tmp_path / "upload.wav")

        assert (decoded.rate, decoded.samples.shape) == (44100, (44100, 2))
        assert decoded.samples == pytest.approx(stereo, abs=1 / 32768)

    def test_a_file_that_is_not_audio_is_an_error(self, tmp_path):
        (tmp_path / "upload.wav").write_text("not audio", encoding="utf-8")

        with pytest.raises(audio.AudioError, match="cannot be decoded"):
            audio.decode(tmp_path / "upload.wav")

    def test_a_file_with_no_samples_is_an_error(self, tmp_path):
        sf.write(tmp_path / "upload.wav", np.zeros(0), 16000)

        with pytest.raises(audio.AudioError, match="holds no audio"):
            audio.decode(tmp_path / "upload.wav")

    def test_a_sample_that_is_not_a_number_is_an_error(self, tmp_path):
        sf.write(tmp_path / "upload.wav", np.array([0.0, np.nan, 0.1]), 16000, subtype="FLOAT")

        with pytest.raises(audio.AudioError, match="not finite"):
            audio.decode(tmp_path / "upload.wav")


class TestNormalise:
    def test_two_channels_become_their_mean(self):
        stereo = np.stack([np.full(10, 0.5), np.full(10, -0.1)], axis=1)

        assert audio.downmix(stereo) == pytest.approx(np.full(10, 0.2))

    @pytest.mark.parametrize("rate", [8000, 22050, 44100, 48000])
    def test_a_tone_keeps_its_level_and_length_at_16_khz(self, rate):
        copy = audio.resample(tone(1000, rate, seconds=2.0), rate)

        assert copy.size == 32000
        assert rms(copy[1600:-1600]) == pytest.approx(0.5 / np.sqrt(2), rel=0.01)

    def test_sound_above_8_khz_is_removed_rather_than_folded_back(self):
        copy = audio.resample(tone(10000, 48000, seconds=2.0), 48000)

        assert rms(copy[1600:-1600]) < 0.005

    def test_16_khz_is_left_as_it_is(self):
        samples = tone(1000, 16000)

        assert audio.resample(samples, 16000) is samples


class TestWriteFlac:
    def test_it_writes_16_bit_flac_and_holds_full_scale(self, tmp_path):
        samples = np.array([0.0, 0.25, -0.25, 1.5, -1.5])

        audio.write_flac(tmp_path / "copy.flac", samples)

        info = sf.info(tmp_path / "copy.flac")
        assert (info.format, info.subtype, info.channels, info.samplerate) == (
            "FLAC",
            "PCM_16",
            1,
            16000,
        )
        written, _ = sf.read(tmp_path / "copy.flac", dtype="int16")
        assert written.tolist() == [0, 8192, -8192, 32767, -32768]


class TestStoreOriginal:
    def test_the_copy_is_the_same_bytes(self, tmp_path):
        (tmp_path / "upload.wav").write_bytes(b"any bytes at all")

        digest = audio.store_original(tmp_path / "upload.wav", tmp_path / "kept" / "original.wav")

        assert (tmp_path / "kept" / "original.wav").read_bytes() == b"any bytes at all"
        assert digest == audio.sha256(tmp_path / "upload.wav")

    def test_storing_it_again_is_allowed(self, tmp_path):
        (tmp_path / "upload.wav").write_bytes(b"any bytes at all")
        first = audio.store_original(tmp_path / "upload.wav", tmp_path / "original.wav")

        assert audio.store_original(tmp_path / "upload.wav", tmp_path / "original.wav") == first

    def test_a_different_file_does_not_replace_it(self, tmp_path):
        (tmp_path / "original.wav").write_bytes(b"the first upload")
        (tmp_path / "upload.wav").write_bytes(b"another upload")

        with pytest.raises(audio.AudioError, match="already holds a different original"):
            audio.store_original(tmp_path / "upload.wav", tmp_path / "original.wav")
        assert (tmp_path / "original.wav").read_bytes() == b"the first upload"
