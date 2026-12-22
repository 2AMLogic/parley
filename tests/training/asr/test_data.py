"""Utterances as the model reads them, and how a batch is padded."""

import numpy as np
import pytest

torch = pytest.importorskip("torch")

from tests.training.asr.support import write_audio
from training.asr.corpus import SAMPLE_RATE, Utterance, write_list
from training.asr.data import IGNORE, UtteranceDataset, collate
from training.asr.normalise import Normaliser
from training.asr.vocabulary import Vocabulary

TEXTS = ("the cat", "a dog's")


def dataset_at(tmp_path):
    root = tmp_path / "data"
    rows = []
    for number, text in enumerate(TEXTS, start=1):
        write_audio(root / f"utt{number}.wav", 1.0, seed=number)
        rows.append(Utterance(f"utt{number}", f"utt{number}.wav", text, 1.0, "S1"))
    write_list(tmp_path / "train.jsonl", rows)
    vocab = Vocabulary.from_text(["the cat a dog's"])
    return UtteranceDataset(rows, root, Normaliser("en"), vocab)


class TestUtteranceDataset:
    def test_labels_are_the_normalised_transcript_in_ids(self, tmp_path):
        dataset = dataset_at(tmp_path)

        assert dataset.labels(0) == dataset.vocab.encode("THE CAT")
        assert dataset.labels(1) == dataset.vocab.encode("A DOG'S")

    def test_an_item_holds_a_scaled_waveform_and_its_labels(self, tmp_path):
        dataset = dataset_at(tmp_path)

        wave, labels = dataset[0]

        assert wave.dtype == np.float32
        assert len(wave) == SAMPLE_RATE
        assert wave.mean() == pytest.approx(0.0, abs=1e-5)
        assert labels.tolist() == dataset.labels(0)

    def test_length_is_the_number_of_utterances(self, tmp_path):
        assert len(dataset_at(tmp_path)) == len(TEXTS)


class TestCollate:
    def test_waves_are_padded_with_zeros_and_labels_with_the_ignore_id(self):
        items = [
            (np.ones(4, dtype=np.float32), np.array([1, 2], dtype=np.int64)),
            (np.ones(2, dtype=np.float32), np.array([3, 4, 5], dtype=np.int64)),
        ]

        batch = collate(items)

        assert batch["input_values"].shape == (2, 4)
        assert batch["input_values"][1].tolist() == [1.0, 1.0, 0.0, 0.0]
        assert batch["labels"].tolist() == [[1, 2, IGNORE], [3, 4, 5]]
        assert batch["lengths"].tolist() == [4, 2]

    def test_an_empty_batch_is_refused(self):
        with pytest.raises(ValueError, match="empty"):
            collate([])
