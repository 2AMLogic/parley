"""A smoke run for both languages on a CPU: a few utterances, a few steps, no downloads.

It exercises the whole path (lists, batches, training, a dev score, a checkpoint, evaluation,
transcription) on tones and made-up sentences, so a machine can show the code runs before it
spends hours on real data.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np
import soundfile as sf
import torch

from training.asr.checkpoint import load_trained
from training.asr.config import (
    Config,
    DataConfig,
    InitConfig,
    ModelConfig,
    TrainConfig,
    load_config,
)
from training.asr.corpus import SAMPLE_RATE, Utterance, write_list
from training.asr.evaluate import transcribe
from training.asr.normalise import Normaliser
from training.asr.train import train
from training.asr.wer import word_error_rate

WORDS = {
    "en": ["ONE", "TWO", "THREE", "FOUR", "FIVE", "CAT", "DOG", "BIRD", "RUNS", "SINGS"],
    "es": ["uno", "dos", "tres", "cuatro", "cinco", "gato", "perro", "pájaro", "corre", "canta"],
}
SPLITS = {"train": 24, "dev": 6, "test": 6}
ENGLISH_CONFIG = Path(__file__).resolve().parent / "configs" / "en-base.yml"


def synthesise(root: Path, language: str, split: str, count: int, seed: int) -> list[Utterance]:
    """Write ``count`` utterances of tones under ``root`` and return them as a list."""
    rng = np.random.default_rng(seed)
    words = WORDS[language]
    directory = root / language
    rows = []
    for number in range(count):
        sentence = [
            words[choice] for choice in rng.integers(0, len(words), size=int(rng.integers(2, 6)))
        ]
        pieces = []
        for word in sentence:
            time = np.arange(int(0.4 * SAMPLE_RATE)) / SAMPLE_RATE
            frequency = 200.0 + 60.0 * words.index(word)
            pieces.append(
                0.3 * np.sin(2 * np.pi * frequency * time) + rng.normal(0, 0.01, time.size)
            )
        samples = np.concatenate(pieces).astype(np.float32)
        audio = directory / split / f"{split}-{number:03d}.wav"
        audio.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(audio), samples, SAMPLE_RATE)
        rows.append(
            Utterance(
                f"{split}-{number:03d}",
                audio.relative_to(root).as_posix(),
                " ".join(sentence),
                len(samples) / SAMPLE_RATE,
                f"S{number % 3}",
            )
        )
    write_list(root / language / f"{split}.jsonl", rows)
    return rows


def smoke_config(language: str, pretrained: bool) -> Config:
    """A tiny config for the smoke run, checked against the register for a checkpoint start."""
    data = DataConfig(
        train=(f"{language}/train.jsonl",),
        dev=(f"{language}/dev.jsonl",),
        max_seconds=30.0,
        min_seconds=0.5,
    )
    model = ModelConfig(
        hidden_size=32, num_hidden_layers=2, num_attention_heads=2, intermediate_size=64
    )
    settings = TrainConfig(epochs=1, learning_rate=1.0e-3, batch_seconds=60.0, warmup_ratio=0.0)
    if pretrained and language == "en":
        config = load_config(ENGLISH_CONFIG)
        return dataclasses.replace(config, name="smoke-en", data=data, train=settings)
    return Config(
        Path(f"smoke-{language}.yml"),
        f"smoke-{language}",
        language,
        InitConfig("scratch"),
        (),
        data,
        model,
        settings,
    )


def run_smoke(
    out: Path,
    *,
    device: str = "cpu",
    steps: int = 2,
    pretrained: bool = False,
    cpu_threads: int | None = None,
    log: Callable[[str], None] = print,
) -> dict:
    """Run the smoke for both languages under ``out`` and return what each scored."""
    root = out / "data"
    summary = {}
    for language in WORDS:
        rows = {
            split: synthesise(root, language, split, count, seed=7 * (position + 1))
            for position, (split, count) in enumerate(SPLITS.items())
        }
        config = smoke_config(language, pretrained)
        log(f"=== smoke {language} ({config.init.mode}) ===")
        report = train(
            config,
            root=root,
            out=out / language,
            device_name=device,
            max_steps=steps,
            workers=0,
            cpu_threads=cpu_threads,
            log=log,
        )
        trained = load_trained(out / language / "best", device=device)
        texts = transcribe(
            trained.model,
            trained.vocab,
            Normaliser(language),
            rows["test"],
            root,
            device=torch.device(device),
        )
        normaliser = Normaliser(language)
        result = word_error_rate([normaliser(row.text) for row in rows["test"]], texts)
        summary[language] = {
            "steps": report["optimizer_steps"],
            "test_wer": result.wer,
            "hypotheses": texts[:3],
            "checkpoint": str(out / language / "best"),
        }
    return summary


def parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="python -m training.asr.smoke",
        description="Run a few training steps on tones for both languages (CPU, no downloads).",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parse = parser()
    parse.add_argument("--out", type=Path, default=Path("runs") / "smoke", help="where to write")
    parse.add_argument("--device", default="cpu")
    parse.add_argument("--steps", type=int, default=2)
    parse.add_argument(
        "--pretrained",
        action="store_true",
        help="start the English model from the accepted checkpoint (downloads it)",
    )
    parse.add_argument("--cpu-threads", type=int)
    args = parse.parse_args(argv)

    summary = run_smoke(
        args.out,
        device=args.device,
        steps=args.steps,
        pretrained=args.pretrained,
        cpu_threads=args.cpu_threads,
    )
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
