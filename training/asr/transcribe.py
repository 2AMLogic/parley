"""Transcribe audio with a trained checkpoint: one line per utterance, on the CPU or a GPU."""

from __future__ import annotations

import argparse
import contextlib
import csv
import sys
from collections.abc import Sequence
from pathlib import Path

import torch

from training.asr.checkpoint import load_trained
from training.asr.corpus import Utterance, audio_seconds, read_list
from training.asr.evaluate import default_device, transcribe
from training.asr.normalise import Normaliser


def transcribe_files(
    trained, files: Sequence[Path], *, device: torch.device, batch_seconds: float = 60.0
) -> list[Utterance]:
    """Transcribe audio files outright; each result carries its path and hypothesis."""
    rows = [Utterance(path.stem, str(path), "", audio_seconds(path), "") for path in files]
    texts = transcribe(
        trained.model,
        trained.vocab,
        Normaliser(trained.language),
        rows,
        Path(""),
        device=device,
        batch_seconds=batch_seconds,
    )
    return [
        Utterance(row.id, str(path), text, row.seconds, "")
        for row, path, text in zip(rows, files, texts, strict=True)
    ]


def parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="python -m training.asr.transcribe",
        description="Transcribe audio files or an utterance list with a checkpoint; TSV comes out.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parse = parser()
    parse.add_argument("--checkpoint", type=Path, required=True)
    parse.add_argument("audio", nargs="*", type=Path, help="audio files to transcribe")
    parse.add_argument("--list", type=Path, help="an utterance list, relative to --root")
    parse.add_argument("--root", type=Path, default=Path("data"), help="the data directory")
    parse.add_argument("--device", default=default_device())
    parse.add_argument("--cpu-threads", type=int, help="threads torch uses on the CPU")
    parse.add_argument("--batch-seconds", type=float, default=60.0)
    parse.add_argument("--out", type=Path, help="write here instead of standard output")
    args = parse.parse_args(argv)
    if not args.audio and args.list is None:
        parse.error("give audio files or --list")

    device = torch.device(args.device)
    if args.cpu_threads:
        torch.set_num_threads(args.cpu_threads)
    trained = load_trained(args.checkpoint, device=device)
    normaliser = Normaliser(trained.language)
    if args.list is not None:
        rows = read_list(args.list if args.list.is_absolute() else args.root / args.list)
        texts = transcribe(
            trained.model,
            trained.vocab,
            normaliser,
            rows,
            args.root,
            device=device,
            batch_seconds=args.batch_seconds,
        )
        found = [
            Utterance(row.id, row.audio, text, row.seconds, row.speaker)
            for row, text in zip(rows, texts, strict=True)
        ]
    else:
        found = transcribe_files(
            trained, args.audio, device=device, batch_seconds=args.batch_seconds
        )

    handle = args.out.open("w", encoding="utf-8", newline="") if args.out else None
    with contextlib.ExitStack() as stack:
        if handle is not None:
            stack.enter_context(handle)
        out = handle or sys.stdout
        writer = csv.writer(out, delimiter="\t", lineterminator="\n")
        for row in found:
            writer.writerow([row.id, row.audio, row.text])
    return 0


if __name__ == "__main__":
    sys.exit(main())
