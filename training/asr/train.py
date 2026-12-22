"""Train the model of a config: CTC on wav2vec 2.0, from an accepted checkpoint or from scratch."""

from __future__ import annotations

import argparse
import json
import math
import platform
import random
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from itertools import pairwise
from pathlib import Path

import numpy as np
import torch
import transformers
import yaml
from safetensors import SafetensorError
from torch.utils.data import DataLoader

from training.asr import model as models
from training.asr.batches import select, training_batches
from training.asr.checkpoint import CONFIG_FILE, VOCAB_FILE, save_trained, weights_match
from training.asr.config import Config, load_config
from training.asr.corpus import SAMPLE_RATE, Utterance, list_stats, read_list
from training.asr.data import UtteranceDataset, collate
from training.asr.evaluate import autocast, default_device, score, transcribe
from training.asr.normalise import Normaliser
from training.asr.vocabulary import Vocabulary

LAST_FILE = "last.pt"
REPORT_FILE = "run.json"
CONFIG_COPY = "train-config.yml"
# What a training state records of itself, by its key in last.pt.
RECORDS = {"init": "starting weights", "vocab": "vocabulary"}
LOG_EVERY = 20
CLIP = 1.0


def read_lists(root: Path, relatives: tuple[str, ...]) -> list[Utterance]:
    """Every utterance of the lists a config names, in the order it names them."""
    rows = []
    for relative in relatives:
        found = read_list(root / relative)
        if not found:
            raise ValueError(f"{relative} holds no utterances")
        rows.extend(found)
    return rows


def precision_for(setting: str, device: torch.device) -> str:
    """The precision a run uses: bf16 only where the device does it, else fp32."""
    if setting == "fp32":
        return "fp32"
    if device.type == "cuda" and torch.cuda.is_bf16_supported():
        return "bf16"
    return "fp32"


def seed_everything(seed: int, deterministic: bool) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.backends.cudnn.benchmark = not deterministic
    torch.backends.cudnn.deterministic = deterministic
    if deterministic:
        torch.use_deterministic_algorithms(True, warn_only=True)


def schedule(total_steps: int, warmup_steps: int) -> Callable[[int], float]:
    """Multiply the learning rate: linearly up for the warm-up, then linearly down to zero."""

    def factor(step: int) -> float:
        if step < warmup_steps:
            return (step + 1) / warmup_steps
        return (total_steps - step) / max(total_steps - warmup_steps, 1)

    return factor


def _require_training_rows(kept: list[Utterance], dropped: dict[str, int]) -> None:
    if not kept:
        counts = ", ".join(f"{name}={count}" for name, count in dropped.items())
        raise ValueError(f"No usable training utterances after filtering ({counts})")


def starting_weights(config: Config) -> dict:
    """Where a run's weights start, as its report and its training state record it."""
    return {
        "mode": config.init.mode,
        "checkpoint": config.init.checkpoint,
        "revision": config.init.revision,
    }


def _checkpoint_records(out: Path, saved: dict) -> dict:
    """What the checkpoint beside a saved training state records of it, or nothing.

    Its config and vocabulary are evidence only if its model matches the state. A fresh run can
    replace the checkpoint and stop before it replaces last.pt.
    """
    try:
        directory = out / "checkpoint"
        init = yaml.safe_load((directory / CONFIG_FILE).read_text(encoding="utf-8"))["init"]
        records = {
            "init": {key: init[key] for key in ("mode", "checkpoint", "revision")},
            "vocab": Vocabulary.load(directory / VOCAB_FILE).symbols,
        }
        return records if weights_match(directory, saved["model"]) else {}
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError, SafetensorError):
        return {}


def _described(start: dict) -> str:
    if start["mode"] == "scratch":
        return "random weights"
    return f"{start['checkpoint']} at revision {start['revision']}"


def resumable_state(out: Path, config: Config, device: torch.device) -> dict | None:
    """The training state in ``out``, if there is one, to continue ``config`` from.

    The state returned names its starting weights and its vocabulary. A state trained from other
    starting weights is refused: restoring it would continue those weights while the run's files
    name the ones ``config`` starts from.
    """
    path = out / LAST_FILE
    if not path.is_file():
        return None
    saved = torch.load(path, map_location=device, weights_only=False)
    if not RECORDS.keys() <= saved.keys():
        # Older states do not carry their records. The checkpoint saved beside them does.
        saved = {**_checkpoint_records(out, saved), **saved}
    missing = [what for record, what in RECORDS.items() if record not in saved]
    wanted = starting_weights(config)
    if missing:
        problem = (
            f"{path} has no record of its {' and '.join(missing)} that can be verified against "
            f"the saved checkpoint, so --resume cannot confirm that {config.name} continues it"
        )
    elif saved["init"] != wanted:
        problem = (
            f"{path} was trained from {_described(saved['init'])}, but {config.name} starts from "
            f"{_described(wanted)}; --resume would continue the old weights under the new record"
        )
    else:
        return saved
    raise ValueError(
        f"{problem}. Nothing in {out} was changed. Start a fresh run with another --out."
    )


def require_saved_vocabulary(out: Path, saved: dict, vocab: Vocabulary) -> None:
    """Refuse to continue ``saved`` unless ``vocab`` holds its symbols, each at its saved id.

    The output layer is restored by position. With another symbol at an id, the row trained
    for the saved symbol would write that one instead.
    """
    if saved["vocab"] == vocab.symbols:
        return
    was, now = set(saved["vocab"]), set(vocab.symbols)
    changes = [
        f"{change} {' '.join(sorted(symbols))}"
        for change, symbols in (("no longer in it:", was - now), ("new in it:", now - was))
        if symbols
    ]
    raise ValueError(
        f"{out / LAST_FILE} was trained to write another vocabulary than this run's "
        f"({'; '.join(changes) or 'the same symbols at other ids'}); --resume would restore "
        f"each trained output row under whatever symbol now has its id. Nothing in {out} was "
        f"changed. Start a fresh run with another --out."
    )


def train(
    config: Config,
    *,
    root: Path,
    out: Path,
    device_name: str | None = None,
    max_steps: int | None = None,
    resume: bool = False,
    workers: int = 2,
    cpu_threads: int | None = None,
    log: Callable[[str], None] = print,
) -> dict:
    """Train ``config`` on the lists under ``root``; return the run's report, saved beside it."""
    if max_steps is not None and max_steps < 1:
        raise ValueError("max_steps must be positive")
    started_at = datetime.now(timezone.utc)
    if cpu_threads:
        torch.set_num_threads(cpu_threads)
    device = torch.device(device_name or default_device())
    settings = config.train
    seed_everything(settings.seed, settings.deterministic)
    precision = precision_for(settings.precision, device)
    normaliser = Normaliser(config.language)
    out.mkdir(parents=True, exist_ok=True)
    saved = resumable_state(out, config, device) if resume else None

    kept, dropped = select(
        read_lists(root, config.data.train),
        min_seconds=config.data.min_seconds,
        max_seconds=config.data.max_seconds,
    )
    empty = sum(1 for row in kept if not normaliser(row.text))
    kept = [row for row in kept if normaliser(row.text)]
    dropped_counts = {
        "by_length": len(dropped),
        "no_transcript": empty,
        "labels_do_not_fit": 0,
    }
    _require_training_rows(kept, dropped_counts)
    model, vocab = models.build(config, (normaliser(row.text) for row in kept))
    if saved is not None:
        require_saved_vocabulary(out, saved, vocab)
    # The first write comes after both resume checks, so a refused resume leaves the earlier run
    # as it was.
    (out / CONFIG_COPY).write_text(yaml.safe_dump(config.to_dict(), allow_unicode=True))
    models.configure_training(model, settings)
    model.to(device)
    dataset = UtteranceDataset(kept, root, normaliser, vocab)
    fittable = []
    for index, row in enumerate(kept):
        labels = dataset.labels(index)
        # Adjacent identical labels need a separating blank in the CTC alignment.
        required = len(labels) + sum(a == b for a, b in pairwise(labels))
        if required <= models.frame_count(model, round(row.seconds * SAMPLE_RATE)):
            fittable.append(row)
    kept = fittable
    unfittable = len(dataset) - len(kept)
    dropped_counts["labels_do_not_fit"] = unfittable
    _require_training_rows(kept, dropped_counts)
    dataset = UtteranceDataset(kept, root, normaliser, vocab)
    dev_rows = read_lists(root, config.data.dev)
    log(
        f"{config.name}: training on {len(kept)} utterances ({list_stats(kept)['hours']} h), "
        f"dev on {len(dev_rows)} ({list_stats(dev_rows)['hours']} h); dropped {len(dropped)} by "
        f"length, {empty} without a transcript, {unfittable} whose labels do not fit"
    )

    # Packing varies by epoch. Use the actual batch counts for the full-run schedule,
    # so stopping early and resuming does not shorten the schedule or skip final batches.
    steps_by_epoch = [
        math.ceil(
            len(
                training_batches(
                    kept, seed=settings.seed + epoch, batch_seconds=settings.batch_seconds
                )
            )
            / settings.grad_accumulation_steps
        )
        for epoch in range(settings.epochs)
    ]
    total_steps = sum(steps_by_epoch)
    step_limit = total_steps if max_steps is None else min(total_steps, max_steps)
    optimizer = torch.optim.AdamW(
        model.parameters(), lr=settings.learning_rate, weight_decay=settings.weight_decay
    )
    step, first_epoch, first_batch = 0, 0, 0
    best_dev = last_dev = math.inf
    train_seconds = dev_seconds = 0.0
    if saved is not None:
        model.load_state_dict(saved["model"])
        optimizer.load_state_dict(saved["optimizer"])
        step = saved["step"]
        if "next_batch" in saved:
            first_epoch, first_batch = saved["epoch"], saved["next_batch"]
        else:
            # Older checkpoints always saved the next epoch, even when the cap stopped
            # mid-epoch. Recover the position from the completed optimizer updates.
            remaining = step
            for epoch_steps in steps_by_epoch:
                if remaining < epoch_steps:
                    break
                remaining -= epoch_steps
                first_epoch += 1
            first_batch = remaining * settings.grad_accumulation_steps
        best_dev, last_dev = saved["best_dev"], saved["last_dev"]
        train_seconds, dev_seconds = saved["train_seconds"], saved["dev_seconds"]
        log(f"resumed at step {step}, epoch {first_epoch}, batch {first_batch}")

    scheduler = torch.optim.lr_scheduler.LambdaLR(
        optimizer,
        schedule(total_steps, round(settings.warmup_ratio * total_steps)),
        last_epoch=step - 1,
    )

    for epoch in range(first_epoch, settings.epochs):
        if step >= step_limit:
            break
        model.train()
        batches = training_batches(
            kept, seed=settings.seed + epoch, batch_seconds=settings.batch_seconds
        )
        start_batch = first_batch if epoch == first_epoch else 0
        if not 0 <= start_batch < len(batches):
            raise ValueError(f"saved batch position {start_batch} is outside epoch {epoch}")
        remaining_batches = batches[start_batch:]
        loader = DataLoader(
            dataset,
            batch_sampler=remaining_batches,
            collate_fn=collate,
            num_workers=workers,
            pin_memory=device.type == "cuda",
        )
        clock = time.perf_counter()
        audio = 0.0
        loss_sum, loss_count = 0.0, 0
        for index, (batch, inputs) in enumerate(
            zip(remaining_batches, loader, strict=True), start=start_batch + 1
        ):
            waves = inputs["input_values"].to(device, non_blocking=True)
            labels = inputs["labels"].to(device, non_blocking=True)
            with autocast(device, precision):
                # The group-normalised base encoder expects zero-padded audio without a mask.
                # CTC therefore counts padded frames. Length-bucketed batches limit that padding.
                loss = model(input_values=waves, labels=labels).loss
            (loss / settings.grad_accumulation_steps).backward()
            loss_sum += loss.detach().float().item()
            loss_count += 1
            audio += sum(kept[i].seconds for i in batch)
            if index % settings.grad_accumulation_steps and index != len(batches):
                continue
            torch.nn.utils.clip_grad_norm_(model.parameters(), CLIP)
            optimizer.step()
            scheduler.step()
            optimizer.zero_grad(set_to_none=True)
            step += 1
            if step % LOG_EVERY == 0 or step == step_limit:
                speed = audio / (time.perf_counter() - clock)
                mean = loss_sum / loss_count
                log(
                    f"epoch {epoch + 1} step {step}/{total_steps} loss {mean:.3f} lr "
                    f"{scheduler.get_last_lr()[0]:.2e} speed {speed:.0f}x"
                )
                loss_sum, loss_count = 0.0, 0
            if step >= step_limit:
                break

        next_epoch, next_batch = (epoch + 1, 0) if index == len(batches) else (epoch, index)
        train_seconds += time.perf_counter() - clock
        clock = time.perf_counter()
        dev_scored = score(
            normaliser,
            "dev",
            dev_rows,
            transcribe(
                model,
                vocab,
                normaliser,
                dev_rows,
                root,
                device=device,
                batch_seconds=settings.batch_seconds,
                workers=0,
                precision=precision,
            ),
        )
        dev_seconds += time.perf_counter() - clock
        last_dev = dev_scored.result.wer
        log(f"epoch {epoch + 1}: dev WER {last_dev:.4f} ({dev_scored.result.errors} errors)")
        save_trained(out / "checkpoint", model, vocab, config)
        if last_dev < best_dev:
            best_dev = last_dev
            save_trained(out / "best", model, vocab, config)
        torch.save(
            {
                "model": model.state_dict(),
                "optimizer": optimizer.state_dict(),
                "scheduler": scheduler.state_dict(),
                "step": step,
                "epoch": next_epoch,
                "next_batch": next_batch,
                "best_dev": best_dev,
                "last_dev": last_dev,
                "train_seconds": train_seconds,
                "dev_seconds": dev_seconds,
                "init": starting_weights(config),
                "vocab": vocab.symbols,
            },
            out / LAST_FILE,
        )

    report = {
        "name": config.name,
        "language": config.language,
        "init": starting_weights(config),
        "sources": list(config.sources),
        "device": torch.cuda.get_device_name(device) if device.type == "cuda" else "cpu",
        "precision": precision,
        "deterministic": settings.deterministic,
        "seed": settings.seed,
        "started": started_at.isoformat(timespec="seconds"),
        "train_seconds": round(train_seconds, 1),
        "dev_seconds": round(dev_seconds, 1),
        "gpu_hours": (
            round((train_seconds + dev_seconds) / 3600, 3) if device.type == "cuda" else None
        ),
        "optimizer_steps": step,
        "epochs": settings.epochs,
        "max_steps": max_steps,
        "train_hours": list_stats(kept)["hours"],
        "train_utterances": len(kept),
        "dev_hours": list_stats(dev_rows)["hours"],
        "dropped": dropped_counts,
        "parameters": sum(parameter.numel() for parameter in model.parameters()),
        "trainable_parameters": sum(
            parameter.numel() for parameter in model.parameters() if parameter.requires_grad
        ),
        "best_dev_wer": best_dev,
        "last_dev_wer": last_dev,
        "torch": torch.__version__,
        "transformers": transformers.__version__,
        "python": platform.python_version(),
    }
    (out / REPORT_FILE).write_text(json.dumps(report, indent=1), encoding="utf-8")
    log(f"done: {step} steps, best dev WER {best_dev:.4f}; report written to {out / REPORT_FILE}")
    return report


def parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="python -m training.asr.train",
        description="Train the model a config describes; the run goes to --out.",
    )


def main(argv=None) -> int:
    parse = parser()
    parse.add_argument("--config", type=Path, required=True)
    parse.add_argument("--root", type=Path, default=Path("data"), help="the data directory")
    parse.add_argument("--out", type=Path, help="where the run goes (default: runs/<config name>)")
    parse.add_argument("--device", help="cuda or cpu (default: cuda when there is one)")
    parse.add_argument("--max-steps", type=int, help="stop after this many optimizer steps")
    parse.add_argument("--resume", action="store_true", help="continue from last.pt in --out")
    parse.add_argument("--workers", type=int, default=2, help="processes that load audio")
    parse.add_argument("--cpu-threads", type=int, help="threads torch uses on the CPU")
    args = parse.parse_args(argv)

    config = load_config(args.config)
    train(
        config,
        root=args.root,
        out=args.out or Path("runs") / config.name,
        device_name=args.device,
        max_steps=args.max_steps,
        resume=args.resume,
        workers=args.workers,
        cpu_threads=args.cpu_threads,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
