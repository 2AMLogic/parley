"""Command line for the pipeline: ``python -m training.mt <stage>`` from the repository root."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from training.mt import (
    backtranslate,
    card,
    data,
    evaluate,
    quantize,
    ternary,
    train,
    vocabulary,
)
from training.mt.common import MtError
from training.mt.config import load
from training.mt.translate import Translator

WORK = Path("training") / "mt" / ".work"
STAGES = (
    ("prepare", "fetch the corpora, clean and split them into data/<split>.tsv"),
    ("vocab", "learn the shared vocabulary from the training pairs"),
    ("encode", "tokenize the three splits"),
    ("train", "train a model, saving best.pt and last.pt"),
    ("all", "prepare, vocab, encode, train, evaluate and write the model card"),
)
CHECKPOINT = "best.pt"


def _config_command(commands, name: str, help_text: str) -> argparse.ArgumentParser:
    command = commands.add_parser(name, help=help_text)
    command.add_argument("--config", type=Path, required=True, help="training configuration (YAML)")
    command.add_argument(
        "--work-dir", type=Path, help=f"where the run's files go (default: {WORK}/<name>)"
    )
    return command


def _work_dir(args: argparse.Namespace, config) -> Path:
    return args.work_dir if args.work_dir else Path.cwd() / WORK / config.name


def _train(args: argparse.Namespace) -> dict:
    config = load(args.config)
    return train.run(config, _work_dir(args, config), args.device)


def _stage(name: str):
    def handler(args: argparse.Namespace) -> dict:
        config = load(args.config)
        work_dir = _work_dir(args, config)
        if name == "prepare":
            return data.prepare(config, work_dir)
        if name == "vocab":
            return vocabulary.train(
                work_dir / "data" / "train.tsv",
                config.vocab["size"],
                config.vocab["sample_pairs"],
                work_dir / vocabulary.VOCABULARY_FILE,
            )
        return train.encode(config, work_dir)

    return handler


def _all(args: argparse.Namespace) -> dict:
    config = load(args.config)
    work_dir = _work_dir(args, config)
    data.prepare(config, work_dir)
    vocabulary.train(
        work_dir / "data" / "train.tsv",
        config.vocab["size"],
        config.vocab["sample_pairs"],
        work_dir / vocabulary.VOCABULARY_FILE,
    )
    train.encode(config, work_dir)
    record = train.run(config, work_dir, args.device)
    evaluate.evaluate(work_dir / CHECKPOINT, work_dir=work_dir)
    (work_dir / "card.md").write_text(card.model_card(work_dir), encoding="utf-8")
    return record


def _evaluate(args: argparse.Namespace) -> dict:
    checkpoint = Path(args.checkpoint)
    return evaluate.evaluate(
        checkpoint,
        work_dir=args.work_dir,
        device_name=args.device,
        with_latency=not args.no_latency,
    )


def _translate(args: argparse.Namespace) -> dict:
    translator = Translator.from_checkpoint(Path(args.checkpoint), _device(args.device))
    sentences = sys.stdin.read().splitlines()
    sys.stdout.write("\n".join(translator(sentences)) + "\n")
    return {"sentences": len(sentences)}


def _device(name: str | None):
    import torch

    return torch.device(name) if name else None


def _backtranslate(args: argparse.Namespace) -> dict:
    return backtranslate.backtranslate(
        Path(args.checkpoint), Path(args.manifest), Path(args.out), device_name=args.device
    )


def _card(args: argparse.Namespace) -> dict:
    text = card.model_card(Path(args.run_dir), checkpoint=args.checkpoint)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return {"run_dir": str(args.run_dir)}


def _baseline(args: argparse.Namespace) -> dict:
    sys.stdout.write(
        card.baseline([Path(run_dir) for run_dir in args.run_dir], checkpoint=args.checkpoint)
    )
    return {"runs": len(args.run_dir)}


def _quantize(args: argparse.Namespace) -> dict:
    written = quantize.quantize_checkpoint(
        Path(args.checkpoint), args.bits, group_size=None if args.bits == 8 else args.group_size
    )
    print(f"{written['file']}: {written['bytes']:,} bytes, sha256 {written['sha256']}")
    return written


def _export_ternary(args: argparse.Namespace) -> dict:
    written = ternary.export(Path(args.checkpoint))
    sizes = written["quantization"]["bytes"]
    print(
        f"{written['file']}: {written['bytes']:,} bytes (ternary weights and their scales "
        f"{sizes['ternary']:,}, float32 tensors {sizes['full_precision']:,}), "
        f"sha256 {written['sha256']}"
    )
    return written


def _results(args: argparse.Namespace) -> dict:
    sys.stdout.write(card.results([Path(run_dir) for run_dir in args.run_dir]))
    return {"runs": len(args.run_dir)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m training.mt", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in STAGES:
        command = _config_command(commands, name, help_text)
        if name in ("train", "all"):
            command.add_argument(
                "--device", help="torch device such as cuda or cpu (default: cuda if present)"
            )
    command = commands.add_parser(
        "evaluate", help="score a checkpoint with chrF and BLEU and time it on a CPU"
    )
    command.add_argument(
        "--checkpoint", required=True, help="path to a .pt file this pipeline trained"
    )
    command.add_argument(
        "--work-dir", type=Path, help="the run's directory (default: the checkpoint's)"
    )
    command.add_argument(
        "--device", help="torch device for the translations (default: cuda if present)"
    )
    command.add_argument(
        "--no-latency", action="store_true", help="skip the CPU latency measurement"
    )
    command = commands.add_parser("translate", help="translate the lines of stdin to stdout")
    command.add_argument("--checkpoint", required=True)
    command.add_argument("--device")
    command = commands.add_parser(
        "backtranslate", help="turn monolingual text into synthetic pairs"
    )
    command.add_argument("--checkpoint", required=True)
    command.add_argument(
        "--manifest", required=True, help="YAML naming the text's source, language and files"
    )
    command.add_argument(
        "--out", required=True, help="directory for pairs.tsv, provenance.json and manifest.yml"
    )
    command.add_argument("--device")
    command = commands.add_parser("card", help="write a model card from a run directory")
    command.add_argument("--run-dir", required=True)
    command.add_argument(
        "--checkpoint", default="best", help="checkpoint name without .pt (default: best)"
    )
    command.add_argument("--out", type=Path, help="file to write (default: stdout)")
    command = commands.add_parser(
        "baseline", help="write the baseline table for the given run directories"
    )
    command.add_argument("--run-dir", action="append", required=True)
    command.add_argument("--checkpoint", default="best")
    command = commands.add_parser(
        "quantize", help="write a checkpoint with 8-bit or 4-bit weights beside a trained one"
    )
    command.add_argument(
        "--checkpoint", required=True, help="path to a float32 .pt file this pipeline trained"
    )
    command.add_argument("--bits", type=int, choices=(8, 4), required=True)
    command.add_argument(
        "--group-size",
        type=int,
        default=quantize.DEFAULT_GROUP_SIZE,
        help="weights per scale at 4 bits (default: 128); 8 bits uses one scale per row",
    )
    command = commands.add_parser(
        "export-ternary",
        help="write a checkpoint with packed 2-bit weights beside one trained with ternary weights",
    )
    command.add_argument(
        "--checkpoint", required=True, help="path to the .pt file a ternary run wrote"
    )
    command = commands.add_parser(
        "results", help="write the results table for the given run directories"
    )
    command.add_argument("--run-dir", action="append", required=True)
    args = parser.parse_args(argv)
    handlers = {
        "prepare": _stage("prepare"),
        "vocab": _stage("vocab"),
        "encode": _stage("encode"),
        "train": _train,
        "all": _all,
        "evaluate": _evaluate,
        "translate": _translate,
        "backtranslate": _backtranslate,
        "card": _card,
        "baseline": _baseline,
        "quantize": _quantize,
        "export-ternary": _export_ternary,
        "results": _results,
    }
    try:
        handlers[args.command](args)
    except MtError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
