"""Utterance lists are what a corpus script writes and what every other command reads."""

import json
import re
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from training.asr.corpus import (
    SAMPLE_RATE,
    Utterance,
    audio_seconds,
    list_stats,
    load_audio,
    normalise_waveform,
    read_list,
    resolve,
    speaker_overlap,
    write_list,
)


def utterance(number, seconds=2.5, speaker="S1"):
    return Utterance(
        f"utt{number:03d}", f"corpus/{number}.flac", f"text {number}", seconds, speaker
    )


class TestLists:
    def test_write_then_read_round_trips(self, tmp_path):
        path = tmp_path / "train.jsonl"
        rows = [utterance(1), utterance(2, 7.25, "S2")]

        write_list(path, rows)

        assert read_list(path) == rows

    @pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\u0085"])
    def test_a_unicode_line_separator_in_a_transcript_round_trips(self, tmp_path, separator):
        path = tmp_path / "train.jsonl"
        rows = [replace(utterance(1), text=f"a{separator}b"), utterance(2)]

        write_list(path, rows)

        assert path.read_bytes().count(b"\n") == 2
        assert read_list(path) == rows

    def test_a_malformed_line_is_reported_by_its_number_in_the_file(self, tmp_path):
        path = tmp_path / "train.jsonl"
        valid = json.dumps(utterance(1).to_dict())
        path.write_text(f"\n{valid}\n{{not json\n", encoding="utf-8")

        with pytest.raises(ValueError, match=rf"^{re.escape(str(path))}: line 3: "):
            read_list(path)

    def test_a_separator_in_a_transcript_does_not_shift_the_line_numbers(self, tmp_path):
        path = tmp_path / "train.jsonl"
        write_list(path, [replace(utterance(1), text="a\u2028b")])
        with path.open("a", encoding="utf-8") as handle:
            handle.write("{not json\n")

        with pytest.raises(ValueError, match=rf"^{re.escape(str(path))}: line 2: "):
            read_list(path)

    def test_the_file_holds_one_object_per_line(self, tmp_path):
        path = tmp_path / "train.jsonl"

        write_list(path, [utterance(1)])

        rows = [json.loads(line) for line in path.read_text().splitlines()]
        assert rows == [
            {
                "id": "utt001",
                "audio": "corpus/1.flac",
                "text": "text 1",
                "seconds": 2.5,
                "speaker": "S1",
            }
        ]

    def test_an_empty_list_writes_an_empty_file(self, tmp_path):
        path = tmp_path / "train.jsonl"

        write_list(path, [])

        assert read_list(path) == []

    def test_a_repeated_id_is_refused(self, tmp_path):
        with pytest.raises(ValueError, match="repeated id"):
            write_list(tmp_path / "train.jsonl", [utterance(1), utterance(1)])

    def test_a_missing_field_is_refused(self):
        data = utterance(1).to_dict()
        del data["speaker"]

        with pytest.raises(ValueError, match="speaker"):
            Utterance.from_dict(data)

    def test_an_unknown_field_is_refused(self):
        data = {**utterance(1).to_dict(), "decoded": "an outside model's transcript"}

        with pytest.raises(ValueError, match="decoded"):
            Utterance.from_dict(data)

    def test_an_absolute_audio_path_is_refused(self, tmp_path):
        with pytest.raises(ValueError, match="relative"):
            write_list(
                tmp_path / "train.jsonl", [Utterance("a", "/data/corpus/1.flac", "t", 1.0, "S1")]
            )
        with pytest.raises(ValueError, match="relative"):
            Utterance.from_dict(utterance(1).to_dict() | {"audio": "/data/corpus/1.flac"})

    def test_a_path_that_climbs_out_of_the_root_is_refused(self, tmp_path):
        with pytest.raises(ValueError, match="relative"):
            write_list(
                tmp_path / "train.jsonl", [Utterance("a", "../elsewhere.flac", "t", 1.0, "S1")]
            )

    def test_an_utterance_without_an_id_is_refused(self):
        with pytest.raises(ValueError, match="id"):
            Utterance("", "a.flac", "text", 1.0, "S1")

    def test_resolve_joins_the_root(self):
        assert resolve(Path("/data"), utterance(1)) == Path("/data/corpus/1.flac")

    def test_stats_count_utterances_hours_and_speakers(self):
        rows = [utterance(1, 1800, "S1"), utterance(2, 900, "S1"), utterance(3, 900, "S2")]

        assert list_stats(rows) == {"utterances": 3, "hours": 1.0, "speakers": 2}

    def test_speaker_overlap_counts_each_pair_of_splits(self):
        train = [utterance(1, speaker="A"), utterance(2, speaker="B")]
        test = [utterance(3, speaker="B"), utterance(4, speaker="C")]

        found = speaker_overlap({"train": train, "test": test})

        assert found == {"train-test": 1}


class TestAudio:
    def write(self, path, samples, rate=SAMPLE_RATE, subtype="PCM_16"):
        sf.write(path, samples, rate, subtype=subtype)
        return path

    def test_seconds_come_from_the_file_header(self, tmp_path):
        path = self.write(tmp_path / "a.wav", np.zeros(SAMPLE_RATE * 3, dtype=np.int16))

        assert audio_seconds(path) == pytest.approx(3.0)

    def test_audio_is_loaded_as_mono_float32_at_the_sample_rate(self, tmp_path):
        left = np.linspace(-1.0, 1.0, SAMPLE_RATE, dtype=np.float32)
        path = self.write(tmp_path / "a.wav", np.stack([left, left], axis=1), subtype="FLOAT")
        loaded = load_audio(path)

        assert loaded.dtype == np.float32
        assert loaded.shape == (SAMPLE_RATE,)
        assert loaded == pytest.approx(left)

    def test_integer_samples_are_scaled(self, tmp_path):
        path = self.write(tmp_path / "a.wav", np.array([0, 16384, -16384], dtype=np.int16))

        assert load_audio(path) == pytest.approx(np.array([0.0, 0.5, -0.5], dtype=np.float32))

    def test_another_sample_rate_is_refused(self, tmp_path):
        path = self.write(tmp_path / "a.wav", np.zeros(8000, dtype=np.int16), rate=8000)

        with pytest.raises(ValueError, match="8000"):
            load_audio(path)

    def test_a_missing_file_says_so(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="missing.flac is not there"):
            load_audio(tmp_path / "missing.flac")

    def test_waveforms_are_scaled_to_zero_mean_and_unit_variance(self):
        samples = np.array([1.0, 3.0] * 8, dtype=np.float32)

        scaled = normalise_waveform(samples)

        assert scaled.mean() == pytest.approx(0.0, abs=1e-6)
        assert scaled.std() == pytest.approx(1.0, abs=1e-3)

    def test_silence_stays_silence(self):
        scaled = normalise_waveform(np.zeros(16000, dtype=np.float32))

        assert not np.isnan(scaled).any()
        assert scaled == pytest.approx(np.zeros(16000, dtype=np.float32))
