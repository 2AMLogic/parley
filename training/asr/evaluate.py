"""Score a trained model on an utterance list: word error rate after the one normalisation."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import torch
from torch.utils.data import DataLoader

from training.asr.batches import evaluation_batches
from training.asr.checkpoint import load_trained
from training.asr.corpus import Utterance, list_stats, read_list
from training.asr.data import UtteranceDataset, collate
from training.asr.model import Wav2Vec2ForCTC, frame_count
from training.asr.normalise import Normaliser
from training.asr.vocabulary import Vocabulary
from training.asr.wer import WerResult, word_error_rate

DECODING = "greedy, no language model"


@dataclass(frozen=True)
class Scored:
    """What a list scored, and each utterance's reference and hypothesis."""

    name: str
    result: WerResult
    hours: float
    rows: list[dict]

    def to_dict(self) -> dict:
        result = self.result
        return {
            "name": self.name,
            "hours": self.hours,
            "utterances": result.utterances,
            "words": result.words,
            "substitutions": result.substitutions,
            "deletions": result.deletions,
            "insertions": result.insertions,
            "errors": result.errors,
            "wer": result.wer if result.words else None,
        }


def transcribe(
    model: Wav2Vec2ForCTC,
    vocab: Vocabulary,
    normaliser: Normaliser,
    utterances: Sequence[Utterance],
    root: Path,
    *,
    device: torch.device,
    batch_seconds: float = 300.0,
    workers: int = 0,
    precision: str = "fp32",
) -> list[str]:
    """The hypothesis for each utterance, in the order of the list.

    The model is put into evaluation mode for the pass and returned to the mode it was in.
    """
    was_training = model.training
    model.eval()
    dataset = UtteranceDataset(utterances, root, normaliser, vocab)
    batches = evaluation_batches(utterances, batch_seconds)
    loader = DataLoader(
        dataset,
        batch_sampler=batches,
        collate_fn=collate,
        num_workers=workers,
        pin_memory=device.type == "cuda",
    )
    texts = [""] * len(utterances)
    with torch.no_grad():
        for batch, inputs in zip(batches, loader, strict=True):
            waves = inputs["input_values"].to(device, non_blocking=True)
            lengths = inputs["lengths"].tolist()
            with autocast(device, precision):
                logits = model(input_values=waves).logits
            ids = logits.argmax(dim=-1).cpu()
            for row, index in enumerate(batch):
                texts[index] = vocab.decode(ids[row, : frame_count(model, lengths[row])])
    model.train(was_training)
    return texts


def score(
    normaliser: Normaliser, name: str, utterances: Sequence[Utterance], texts: Sequence[str]
) -> Scored:
    """Compare hypotheses with their references; a reference passes through the normaliser."""
    references = [normaliser(utterance.text) for utterance in utterances]
    rows = [
        {"id": utterance.id, "audio": utterance.audio, "reference": reference, "hypothesis": text}
        for utterance, reference, text in zip(utterances, references, texts, strict=True)
    ]
    return Scored(name, word_error_rate(references, texts), list_stats(utterances)["hours"], rows)


def autocast(device: torch.device, precision: str):
    return torch.autocast(device.type, dtype=torch.bfloat16, enabled=precision == "bf16")


def default_device() -> str:
    return "cuda" if torch.cuda.is_available() else "cpu"


def parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="python -m training.asr.evaluate",
        description="Score a checkpoint on utterance lists and write the word error rate to --out.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parse = parser()
    parse.add_argument("--checkpoint", type=Path, required=True)
    parse.add_argument(
        "--list",
        action="append",
        required=True,
        metavar="NAME=FILE",
        help="an utterance list with the name its score goes under; repeatable",
    )
    parse.add_argument("--root", type=Path, default=Path("data"), help="the data directory")
    parse.add_argument("--device", default=default_device())
    parse.add_argument("--cpu-threads", type=int, help="threads torch uses on the CPU")
    parse.add_argument("--batch-seconds", type=float, default=300.0)
    parse.add_argument("--workers", type=int, default=0)
    parse.add_argument("--precision", choices=("fp32", "bf16"), default="fp32")
    parse.add_argument("--out", type=Path, help="where to write (default: beside the checkpoint)")
    parse.add_argument("--limit", type=int, help="score only the first N utterances")
    args = parse.parse_args(argv)

    device = torch.device(args.device)
    if args.cpu_threads:
        torch.set_num_threads(args.cpu_threads)
    trained = load_trained(args.checkpoint, device=device)
    normaliser = Normaliser(trained.language)
    out = args.out or trained.directory / "wer"
    out.mkdir(parents=True, exist_ok=True)
    for named in args.list:
        name, separator, path = named.partition("=")
        if not separator or not name.strip():
            print(f"--list takes NAME=FILE, not {named!r}", file=sys.stderr)
            return 2
        utterances = read_list(args.root / path)
        if args.limit is not None:
            utterances = utterances[: args.limit]
        started = time.perf_counter()
        texts = transcribe(
            trained.model,
            trained.vocab,
            normaliser,
            utterances,
            args.root,
            device=device,
            batch_seconds=args.batch_seconds,
            workers=args.workers,
            precision=args.precision,
        )
        seconds = time.perf_counter() - started
        scored = score(normaliser, name, utterances, texts)
        result = scored.result
        summary = {
            **scored.to_dict(),
            "list": path,
            "limit": args.limit,
            "checkpoint": str(args.checkpoint),
            "config": trained.name,
            "normalisation": normaliser.describe(),
            "decoding": DECODING,
            "device": torch.cuda.get_device_name(device) if device.type == "cuda" else "cpu",
            "precision": args.precision,
            "seconds": round(seconds, 1),
            "torch": torch.__version__,
        }
        stem = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        (out / f"{stem}-wer.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
        with (out / f"{stem}-hyps.jsonl").open("w", encoding="utf-8") as handle:
            for row in scored.rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(
            f"WER {result.wer:.4f}  S={result.substitutions} D={result.deletions} "
            f"I={result.insertions} N={result.words}  {name}"
            + (f"  (the first {args.limit} utterances only)" if args.limit is not None else "")
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
