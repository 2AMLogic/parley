"""A trained model on disk: its weights, its vocabulary and the config it was trained from."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import torch
import yaml
from transformers import Wav2Vec2ForCTC

from training.asr.config import Config
from training.asr.vocabulary import Vocabulary

CONFIG_FILE = "config.yml"
VOCAB_FILE = "vocab.json"


@dataclass(frozen=True)
class Trained:
    """A trained model, ready to transcribe, with what it needs to prepare text."""

    model: Wav2Vec2ForCTC
    vocab: Vocabulary
    language: str
    name: str
    directory: Path


def save_trained(directory: Path, model: Wav2Vec2ForCTC, vocab: Vocabulary, config: Config) -> None:
    """Write a checkpoint: the weights, the vocabulary and the validated config."""
    directory.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(directory)
    vocab.save(directory / VOCAB_FILE)
    text = yaml.safe_dump(config.to_dict(), sort_keys=False, allow_unicode=True)
    (directory / CONFIG_FILE).write_text(text, encoding="utf-8")


def load_trained(directory: Path, *, device: str | torch.device = "cpu") -> Trained:
    """Read the checkpoint at ``directory`` onto ``device``, ready to transcribe."""
    directory = Path(directory)
    for name in (CONFIG_FILE, VOCAB_FILE, "config.json"):
        if not (directory / name).is_file():
            raise FileNotFoundError(f"{directory} is not a checkpoint: {name} is missing")
    data = yaml.safe_load((directory / CONFIG_FILE).read_text(encoding="utf-8"))
    model = Wav2Vec2ForCTC.from_pretrained(directory).to(device).eval()
    return Trained(
        model, Vocabulary.load(directory / VOCAB_FILE), data["language"], data["name"], directory
    )
