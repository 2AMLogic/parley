"""Translate text with a trained checkpoint."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import torch

from training.mt import vocabulary
from training.mt.common import PAD, MtError, sha256_file
from training.mt.config import Config
from training.mt.model import TinyTransformer
from training.mt.train import load_checkpoint


def pad(sequences: list[list[int]]) -> torch.Tensor:
    """A [batch, time] tensor of token id sequences, padded to the longest."""
    batch = torch.full(
        (len(sequences), max(map(len, sequences), default=0)), PAD, dtype=torch.int64
    )
    for row, ids in enumerate(sequences):
        if ids:
            batch[row, : len(ids)] = torch.tensor(ids, dtype=torch.int64)
    return batch


class Translator:
    """A checkpoint's model and vocabulary, bound to one device."""

    def __init__(
        self,
        model: TinyTransformer,
        tokenizer,
        config: Config,
        device: torch.device,
        sources: list[str],
        state: dict[str, Any] | None = None,
    ):
        self.model = model
        self.tokenizer = tokenizer
        self.config = config
        self.device = device
        self.sources = list(sources)
        self.max_tokens = config.vocab["max_tokens"]
        self.state = state if state is not None else {}

    @classmethod
    def from_checkpoint(cls, path: Path, device: torch.device | None = None) -> Translator:
        """Bind ``path``, a float32 checkpoint or a quantized one; both load as float32 weights."""
        model, state = load_checkpoint(path, device)
        tokenizer_path = path.parent / vocabulary.VOCABULARY_FILE
        if not tokenizer_path.is_file():
            raise MtError(
                f"{tokenizer_path} is missing: the vocabulary trained with {path.name} is needed"
            )
        if sha256_file(tokenizer_path) != state["vocabulary_sha256"]:
            raise MtError(
                f"{tokenizer_path} differs from the vocabulary {path.name} was trained with"
            )
        device = next(model.parameters()).device
        return cls(
            model,
            vocabulary.load(tokenizer_path),
            Config.from_record(state["config"]),
            device,
            state["sources"],
            state,
        )

    @torch.no_grad()
    def __call__(self, sentences: list[str], batch_sentences: int = 32) -> list[str]:
        """Translations of ``sentences`` in the same order; a blank line gives a blank line."""
        results = [""] * len(sentences)
        order = [i for i, text in enumerate(sentences) if text.strip()]
        order.sort(key=lambda i: -len(sentences[i]))
        for start in range(0, len(order), batch_sentences):
            chosen = order[start : start + batch_sentences]
            ids = vocabulary.encode(self.tokenizer, [sentences[i] for i in chosen], self.max_tokens)
            output = self.model.generate(pad(ids).to(self.device), self.max_tokens - 1)
            for i, text in zip(
                chosen, vocabulary.decode(self.tokenizer, output.tolist()), strict=True
            ):
                results[i] = text.strip()
        return results
