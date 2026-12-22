"""Utterances as a model reads them: a scaled waveform and the ids of its transcript."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np
import torch
from torch.utils.data import Dataset

from training.asr.corpus import Utterance, load_audio, normalise_waveform, resolve
from training.asr.normalise import Normaliser
from training.asr.vocabulary import Vocabulary

IGNORE = -100


class UtteranceDataset(Dataset):
    """One utterance per item: its waveform and the ids of its normalised transcript."""

    def __init__(
        self, utterances: Sequence[Utterance], root: Path, normaliser: Normaliser, vocab: Vocabulary
    ) -> None:
        self.utterances = list(utterances)
        self.root = Path(root)
        self.normaliser = normaliser
        self.vocab = vocab

    def __len__(self) -> int:
        return len(self.utterances)

    def labels(self, index: int) -> list[int]:
        """The label ids of utterance ``index``."""
        return self.vocab.encode(self.normaliser(self.utterances[index].text))

    def __getitem__(self, index: int) -> tuple[np.ndarray, np.ndarray]:
        utterance = self.utterances[index]
        samples = load_audio(resolve(self.root, utterance))
        return normalise_waveform(samples), np.asarray(self.labels(index), dtype=np.int64)


def collate(items: Sequence[tuple[np.ndarray, np.ndarray]]) -> dict[str, torch.Tensor]:
    """Pad a batch to its longest waveform and its longest label sequence.

    ``lengths`` holds each waveform's true length in samples, before padding.
    """
    if not items:
        raise ValueError("an empty batch cannot be collated")
    longest_wave = max(len(wave) for wave, _ in items)
    longest_labels = max(len(label) for _, label in items)
    input_values = torch.zeros(len(items), longest_wave)
    targets = torch.full((len(items), longest_labels), IGNORE, dtype=torch.long)
    for row, (wave, label) in enumerate(items):
        input_values[row, : len(wave)] = torch.from_numpy(wave)
        targets[row, : len(label)] = torch.from_numpy(label)
    lengths = torch.tensor([len(wave) for wave, _ in items], dtype=torch.long)
    return {"input_values": input_values, "labels": targets, "lengths": lengths}
