"""Encode the prepared pairs, train a model, and save checkpoints that carry their own provenance.

A checkpoint records the configuration, the sources, the digests of the data and vocabulary it
saw, the environment and the time spent, so a model card can be written from it and nothing else.
"""

from __future__ import annotations

import itertools
import math
import os
import random
import time
from pathlib import Path
from typing import Any

import torch
import torch.nn.functional as F
from tokenizers import Tokenizer

from training.mt import data, quantize, synthetic, ternary, vocabulary
from training.mt.common import (
    CHECKPOINT_FORMAT,
    PAD,
    MtError,
    environment,
    git_commit,
    read_json,
    register_root,
    sha256_file,
    work_dir_lock,
    write_json,
)
from training.mt.config import Config, gate
from training.mt.model import TinyTransformer

CHECKPOINT_VERSION = 1
# A run record with this key lists the sources of every checkpoint it was fine-tuned from.
ANCESTRY = "sources_include_ancestors"
LINES_AT_A_TIME = 50_000
SIDES = ("src", "tgt")


def encode_pairs(
    pairs: Path, tokenizer: Tokenizer, max_tokens: int, *, drop_truncated: bool
) -> dict[str, Any]:
    """Each side as a flat id array and offsets: example ``i`` spans ``offsets[i]:offsets[i+1]``."""
    chunks: dict[str, list[torch.Tensor]] = {side: [] for side in SIDES}
    offsets: dict[str, list[int]] = {side: [0] for side in SIDES}
    dropped = 0
    kept = 0
    with pairs.open(encoding="utf-8") as handle:
        while lines := list(itertools.islice(handle, LINES_AT_A_TIME)):
            texts = [line.rstrip("\n").split("\t") for line in lines]
            if any(len(parts) != 2 for parts in texts):
                raise MtError(
                    f"{pairs} must hold a source and a target on each line, separated by a tab"
                )
            encoded = [
                vocabulary.encode(tokenizer, [parts[index] for parts in texts], max_tokens)
                for index in (0, 1)
            ]
            keep = []
            for number, (src_ids, tgt_ids) in enumerate(zip(*encoded, strict=True)):
                if drop_truncated and (len(src_ids) == max_tokens or len(tgt_ids) == max_tokens):
                    dropped += 1
                else:
                    keep.append(number)
            for side, ids_per_pair in zip(SIDES, encoded, strict=True):
                flat: list[int] = []
                for number in keep:
                    flat.extend(ids_per_pair[number])
                    offsets[side].append(offsets[side][-1] + len(ids_per_pair[number]))
                if flat:
                    chunks[side].append(torch.tensor(flat, dtype=torch.int32))
            kept += len(keep)
    return {
        **{
            side: {
                "ids": torch.cat(chunks[side])
                if chunks[side]
                else torch.zeros(0, dtype=torch.int32),
                "offsets": torch.tensor(offsets[side], dtype=torch.int64),
            }
            for side in SIDES
        },
        "pairs": kept,
        "dropped_truncated": dropped,
    }


def _pair_provenance(config: Config) -> dict[str, Any]:
    """The declared Parley release and source IDs that follow the pairs into a model card."""
    return {"dataset": config.raw["dataset"], "sources": sorted(config.sources)}


def _prepared_provenance(config: Config, data_dir: Path) -> dict[str, Any]:
    """Bind the split declarations to the preparation record when one accompanies the TSVs."""
    declared = _pair_provenance(config)
    path = data_dir / "prepare.json"
    try:
        prepared = read_json(path)
    except FileNotFoundError:
        return declared  # Operator-supplied TSVs are declared in the configuration.
    except (OSError, ValueError) as error:
        raise MtError(f"{path}: cannot read preparation provenance: {error}") from None

    if not isinstance(prepared, dict) or not isinstance(prepared.get("sha256"), dict):
        raise MtError(f"{path}: missing split digests; run prepare again")
    for split in data.SPLITS:
        pairs = data_dir / f"{split}.tsv"
        if prepared["sha256"].get(pairs.name) != sha256_file(pairs):
            raise MtError(
                f"{pairs}: does not match the digest in {path}; run prepare again, "
                "or put operator-supplied TSVs in a work directory without a preparation record"
            )

    sources = prepared.get("sources")
    if not isinstance(sources, list) or not all(isinstance(source, str) for source in sources):
        raise MtError(f"{path}: missing prepared sources; run prepare again")
    provenance = {
        "sources": sorted(sources),
        # Older preparation records recorded only sources. They cannot certify a dataset.
        "dataset": prepared.get("dataset", declared["dataset"]),
    }
    for field, value in provenance.items():
        if value != declared[field]:
            raise MtError(
                f"{path}: prepared {field} {value!r} differs from the config's {declared[field]!r}"
            )
    return provenance


def encode(config: Config, work_dir: Path) -> dict[str, Any]:
    """Tokenize the three splits; training pairs that would be truncated are dropped, not cut.

    The config's synthetic pairs, if any, are added to the training split and to no other.
    """
    extra = synthetic.load(config)
    with work_dir_lock(work_dir):
        return _encode(config, work_dir, extra)


def _encode(config: Config, work_dir: Path, extra: dict[str, Any] | None) -> dict[str, Any]:
    tokenizer = vocabulary.load(work_dir / vocabulary.VOCABULARY_FILE)
    data_dir = work_dir / "data"
    provenance = _prepared_provenance(config, data_dir)
    summary = {}
    for split in data.SPLITS:
        encoded = encode_pairs(
            data_dir / f"{split}.tsv",
            tokenizer,
            config.vocab["max_tokens"],
            drop_truncated=split == "train",
        )
        summary[split] = {"dropped_truncated": encoded["dropped_truncated"]}
        if split == "train" and extra is not None:
            encoded, summary["synthetic"] = _add_synthetic(
                config, encoded, extra, tokenizer, data_dir
            )
        encoded.update(provenance)
        torch.save(encoded, data_dir / f"{split}.pt")
        summary[split]["pairs"] = encoded["pairs"]
    write_json(data_dir / "encode.json", summary)
    return summary


def _clean_synthetic(config: Config, out: Path) -> dict[str, Any]:
    """Write the config's synthetic pairs to ``out``, filtered as the fetched corpora are."""
    limits = data.limits_of(config)
    text = (Path(config.data["synthetic"]) / synthetic.PAIRS_FILE).read_text(encoding="utf-8")
    lines = text.removesuffix("\n").split("\n") if text else []
    dropped = dict.fromkeys(data.DROP_REASONS, 0)
    kept: dict[str, None] = {}
    for line in lines:
        parts = [data.normalize(part) for part in line.split("\t")]
        if len(parts) != 2 or not all(parts):
            dropped["misaligned"] += 1
        elif reason := data.keep(*parts, limits):
            dropped[reason] += 1
        elif (pair := "\t".join(parts)) in kept:
            dropped["duplicate"] += 1
        else:
            kept[pair] = None
    out.write_text("".join(f"{pair}\n" for pair in kept), encoding="utf-8", newline="\n")
    return {"read": len(lines), "dropped": dropped}


def _add_synthetic(
    config: Config,
    encoded: dict[str, Any],
    record: dict[str, Any],
    tokenizer: Tokenizer,
    data_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``encoded`` followed by the synthetic pairs, and the record of how many were used."""
    cleaned = data_dir / "synthetic.tsv"
    counts = _clean_synthetic(config, cleaned)
    added = encode_pairs(cleaned, tokenizer, config.vocab["max_tokens"], drop_truncated=True)
    if not added["pairs"]:
        raise MtError(
            f"none of the {counts['read']} synthetic pairs survives filtering and truncation, "
            "so remove data.synthetic or check the pairs"
        )
    record = {
        **record,
        **counts,
        "dropped_truncated": added["dropped_truncated"],
        "pairs": added["pairs"],
    }
    joined: dict[str, Any] = {
        side: {
            "ids": torch.cat([encoded[side]["ids"], added[side]["ids"]]),
            "offsets": torch.cat(
                [
                    encoded[side]["offsets"],
                    added[side]["offsets"][1:] + encoded[side]["offsets"][-1],
                ]
            ),
        }
        for side in SIDES
    }
    joined["pairs"] = encoded["pairs"] + added["pairs"]
    joined["dropped_truncated"] = encoded["dropped_truncated"]
    joined["synthetic"] = record
    return joined, record


def _check_synthetic(config: Config, encoded: dict[str, Any], path: Path) -> dict[str, Any] | None:
    """The record of the synthetic pairs in ``encoded``, refused unless they are the config's.

    ``train`` can run alone on a copied or hand-filled ``data/``, so the refusals are made again.
    """
    current = synthetic.load(config)
    stored = encoded.get("synthetic")
    if current is None and stored is not None:
        raise MtError(
            f"{path} holds synthetic pairs, but the config names none under data.synthetic: "
            "run encode again"
        )
    if current is not None and (
        stored is None or any(stored.get(key) != value for key, value in current.items())
    ):
        raise MtError(
            f"{path} was not encoded with the synthetic pairs in data.synthetic: run encode again"
        )
    return stored


def load_encoded(path: Path) -> dict[str, Any]:
    return torch.load(path, weights_only=True)


def _training_split(path: Path, config: Config) -> dict[str, Any]:
    encoded = load_encoded(path)
    for field, expected in _pair_provenance(config).items():
        if encoded.get(field) != expected:
            raise MtError(
                f"{path}: encoded {field} {encoded.get(field)!r} differs from "
                f"the config's {expected!r}; check the pairs and run encode again"
            )
    return encoded


def example_lengths(encoded: dict[str, Any]) -> torch.Tensor:
    return torch.maximum(
        torch.diff(encoded["src"]["offsets"]), torch.diff(encoded["tgt"]["offsets"])
    )


def pad_batch(encoded: dict[str, Any], side: str, indices: list[int]) -> torch.Tensor:
    """A [batch, time] tensor of the chosen examples, padded to the longest."""
    ids, offsets = encoded[side]["ids"], encoded[side]["offsets"]
    lengths = [int(offsets[index + 1] - offsets[index]) for index in indices]
    batch = torch.full((len(indices), max(lengths, default=0)), PAD, dtype=torch.int64)
    for row, (index, length) in enumerate(zip(indices, lengths, strict=True)):
        start = int(offsets[index])
        batch[row, :length] = ids[start : start + length].to(torch.int64)
    return batch


def batches(
    lengths: torch.Tensor, batch_tokens: int, generator: torch.Generator
) -> list[list[int]]:
    """Examples grouped so a padded batch holds about ``batch_tokens`` positions, shuffled."""
    order = torch.argsort(lengths.double() + torch.rand(len(lengths), generator=generator) * 8)
    groups: list[list[int]] = []
    current: list[int] = []
    longest = 0
    for index in order.tolist():
        longest = max(longest, int(lengths[index]))
        if current and longest * (len(current) + 1) > batch_tokens:
            groups.append(current)
            current, longest = [], int(lengths[index])
        current.append(index)
    if current:
        groups.append(current)
    order = torch.randperm(len(groups), generator=generator).tolist()
    return [groups[position] for position in order]


def learning_rate(step: int, base: float, warmup: int) -> float:
    """Linear warmup, then the inverse square root of the step."""
    warmup = max(warmup, 1)
    if step < warmup:
        return base * (step + 1) / warmup
    return base * math.sqrt(warmup / step)


@torch.no_grad()
def cross_entropy(
    model: TinyTransformer, encoded: dict[str, Any], batch_tokens: int, device: torch.device
) -> float:
    """Mean cross-entropy per target token of ``encoded`` on ``device``."""
    was_training = model.training
    model.eval()
    total = torch.zeros((), device=device)
    count = 0
    generator = torch.Generator().manual_seed(0)
    for indices in batches(example_lengths(encoded), batch_tokens, generator):
        src = pad_batch(encoded, "src", indices).to(device)
        tgt = pad_batch(encoded, "tgt", indices).to(device)
        logits = model(src, tgt[:, :-1])
        loss = F.cross_entropy(
            logits.reshape(-1, logits.shape[-1]),
            tgt[:, 1:].reshape(-1),
            ignore_index=PAD,
            reduction="sum",
        )
        total += loss
        count += int((tgt[:, 1:] != PAD).sum())
    model.train(was_training)
    return float(total) / max(count, 1)


def model_arguments(config: Config, vocab_size: int) -> dict[str, Any]:
    """The constructor arguments of the model a run trains on a vocabulary of ``vocab_size``.

    The validated ``model`` section is exactly the architecture ``TinyTransformer`` takes beyond
    the vocabulary, so one mapping builds the model and is stored in its checkpoints.
    """
    return {"vocab_size": vocab_size, **config.model}


def detached_weights(weights: dict[str, torch.Tensor]) -> dict[str, torch.Tensor]:
    """``weights`` on the CPU, each distinct tensor copied once.

    The embedding and the output layer are one tensor in the model. Copying it once keeps them
    one tensor in a checkpoint, so its size does not count that matrix twice.
    """
    copies: dict[int, torch.Tensor] = {}
    detached = {}
    for name, tensor in weights.items():
        key = tensor.data_ptr()
        if key not in copies:
            copies[key] = tensor.detach().to("cpu", copy=True)
        detached[name] = copies[key]
    return detached


def save_checkpoint(
    path: Path,
    weights: dict[str, torch.Tensor],
    config: Config,
    run: dict[str, Any],
    step: int,
    model_args: dict[str, Any],
) -> dict[str, Any]:
    """Write ``path`` and return the provenance stored in it.

    ``model_args`` is the mapping the run's model was built with, kept so the checkpoint
    rebuilds that model and no other.
    """
    state = {
        "format": CHECKPOINT_FORMAT,
        "version": CHECKPOINT_VERSION,
        "step": step,
        "model_args": model_args,
        "model": detached_weights(weights),
        "vocabulary_sha256": run["vocabulary_sha256"],
        "config": config.raw,
        "sources": run.get("sources", config.sources),
        "run": run,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(state, path)
    return {"file": path.name, "sha256": sha256_file(path), "step": step}


def _read_checkpoint(path: Path) -> dict[str, Any]:
    try:
        state = torch.load(path, map_location="cpu", weights_only=True)
    except OSError as error:
        raise MtError(f"cannot read checkpoint {path}: {error}") from None
    if not isinstance(state, dict) or state.get("format") != CHECKPOINT_FORMAT:
        raise MtError(
            f"{path} was not trained by this pipeline, so its output may not enter the data "
            "(CLAUDE.md rule 3: only Parley's own models translate or label)"
        )
    return state


def load_checkpoint(
    path: Path, device: torch.device | None = None
) -> tuple[TinyTransformer, dict[str, Any]]:
    """The model and provenance in ``path``, float32 or quantized. A file this pipeline did not
    train is refused."""
    state = _read_checkpoint(path)
    model = TinyTransformer(**state["model_args"])
    model.load_state_dict(quantize.rebuild(state["model"]))
    model.to(device if device is not None else torch.device("cpu"))
    model.eval()
    return model, state


def checkpoint_sources(path: Path, state: dict[str, Any]) -> list[str]:
    """All sources to credit when reusing the weights in ``path``, including those behind its
    back-translated pairs and the checkpoints it was fine-tuned from.

    A fine-tune made before runs recorded their ancestors' sources lists only its own. Its parent
    is then read from the run directory beside it and must be the file the run started from;
    otherwise the weights are refused.
    """
    run = state["run"]
    generator = (run.get("synthetic") or {}).get("trained_on", [])
    sources = [*state["sources"], *generator]
    init = run.get("init_from")
    if init is not None and not run.get(ANCESTRY):
        parent = path.resolve().parent.parent / init["run"] / "best.pt"
        if not parent.is_file() or sha256_file(parent) != init["checkpoint_sha256"]:
            raise MtError(
                f"{path} does not record the sources of the checkpoint it was fine-tuned from, "
                f"and {parent} is not that checkpoint: restore it or train again"
            )
        sources += checkpoint_sources(parent, _read_checkpoint(parent))
    return list(dict.fromkeys(sources))


def uses_bf16(device: torch.device) -> bool:
    """Whether a run on ``device`` trains its forward pass under bf16 autocast."""
    return device.type == "cuda" and torch.cuda.is_bf16_supported()


def run(config: Config, work_dir: Path, device_name: str | None = None) -> dict[str, Any]:
    """Train from ``config`` into ``work_dir``, saving ``best.pt``, ``last.pt`` and ``run.json``."""
    device = torch.device(device_name or ("cuda" if torch.cuda.is_available() else "cpu"))
    if device.type == "cuda" and not torch.cuda.is_available():
        raise MtError("CUDA was asked for but no GPU is visible")
    torch.manual_seed(config.seed)
    random.seed(config.seed)
    data_dir = work_dir / "data"
    tokenizer_path = work_dir / vocabulary.VOCABULARY_FILE
    tokenizer = vocabulary.load(tokenizer_path)
    encoded = {
        split: _training_split(data_dir / f"{split}.pt", config) for split in ("train", "dev")
    }
    if not example_lengths(encoded["train"]).numel():
        raise MtError(
            f"the encoded training split in {data_dir / 'train.pt'} has no pairs to train on: "
            f"encoding drops every pair that needs vocab.max_tokens={config.vocab['max_tokens']} "
            "tokens or more, so raise vocab.max_tokens or check data/train.tsv"
        )
    if not example_lengths(encoded["dev"]).numel():
        raise MtError(
            f"the encoded development split in {data_dir / 'dev.pt'} has no pairs, so there is no "
            "dev loss to choose a checkpoint by: raise data.dev_fraction or check data/dev.tsv"
        )
    used = _check_synthetic(config, encoded["train"], data_dir / "train.pt")
    sources = config.sources
    if used is not None:
        sources = list(dict.fromkeys([*sources, used["source"]]))
    settings_train = config.train
    vocabulary_size = tokenizer.get_vocab_size()
    model_args = model_arguments(config, vocabulary_size)
    model = TinyTransformer(**model_args).to(device)
    run_record: dict[str, Any] = {
        "config": config.raw,
        "sources": sources,
        "vocabulary_sha256": sha256_file(tokenizer_path),
        "vocabulary_size": vocabulary_size,
        "parameters": model.parameter_count(),
        "init_from": None,
        ANCESTRY: True,
    }
    if used is not None:
        run_record["synthetic"] = used
    if config.path is not None:
        try:
            root = register_root(config.path)
            run_record["config_file"] = Path(os.path.relpath(config.path, root)).as_posix()
        except MtError:
            run_record["config_file"] = str(config.path)
    if settings_train["init_from"] is not None:
        name = settings_train["init_from"]
        init_path = work_dir.parent / name / "best.pt"
        previous = _read_checkpoint(init_path)
        if previous["vocabulary_sha256"] != run_record["vocabulary_sha256"]:
            raise MtError(f"the {name} checkpoint was trained with a different vocabulary")
        dataset = Config.from_record(previous["config"]).dataset
        if dataset is not None and dataset != config.dataset:
            raise MtError(
                f"the {name} checkpoint used Parley release {dataset['name']} "
                f"{dataset['version']}, which conflicts with this fine-tune's 'dataset' declaration"
            )
        inherited = checkpoint_sources(init_path, previous)
        root = register_root(config.path.parent if config.path is not None else Path.cwd())
        gate(init_path, [("checkpoint provenance", {"sources": inherited})], root)
        run_record["sources"] = list(dict.fromkeys([*sources, *inherited]))
        model.load_state_dict(previous["model"])
        run_record["init_from"] = {"run": name, "checkpoint_sha256": sha256_file(init_path)}
    if model_args["ternary"]:
        run_record["ternary"] = ternary.run_record(
            model, model_args["ternary_group_size"], run_record["init_from"]
        )

    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=settings_train["lr"],
        betas=(0.9, 0.98),
        eps=1e-9,
        weight_decay=settings_train["weight_decay"],
    )
    amp = uses_bf16(device)
    autocast = torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=amp)
    lengths = example_lengths(encoded["train"])
    generator = torch.Generator().manual_seed(config.seed)
    log: list[dict[str, Any]] = []
    best = math.inf
    best_weights: dict[str, torch.Tensor] | None = None
    best_step = 0
    step = 0
    tokens = 0
    started = time.perf_counter()
    model.train()
    while step < settings_train["max_steps"]:
        for indices in batches(lengths, settings_train["batch_tokens"], generator):
            step += 1
            rate = learning_rate(step, settings_train["lr"], settings_train["warmup_steps"])
            for group in optimizer.param_groups:
                group["lr"] = rate
            src = pad_batch(encoded["train"], "src", indices).to(device)
            tgt = pad_batch(encoded["train"], "tgt", indices).to(device)
            optimizer.zero_grad(set_to_none=True)
            with autocast:
                logits = model(src, tgt[:, :-1])
                loss = F.cross_entropy(
                    logits.reshape(-1, logits.shape[-1]),
                    tgt[:, 1:].reshape(-1),
                    ignore_index=PAD,
                    label_smoothing=settings_train["label_smoothing"],
                )
            loss.backward()
            if settings_train["grad_clip"] > 0:
                torch.nn.utils.clip_grad_norm_(model.parameters(), settings_train["grad_clip"])
            optimizer.step()
            tokens += int((tgt[:, 1:] != PAD).sum())
            last = step == settings_train["max_steps"]
            if step % settings_train["log_every"] == 0 or last:
                elapsed = time.perf_counter() - started
                log.append(
                    {
                        "step": step,
                        "loss": round(float(loss.detach()), 4),
                        "learning_rate": rate,
                        "tokens_per_second": round(tokens / elapsed, 1),
                    }
                )
            if step % settings_train["validate_every"] == 0 or last:
                dev = cross_entropy(model, encoded["dev"], settings_train["batch_tokens"], device)
                log.append({"step": step, "dev_loss": round(dev, 4)})
                if dev < best:
                    best, best_step = dev, step
                    best_weights = detached_weights(model.state_dict())
            if last:
                break

    wall = time.perf_counter() - started
    run_record.update(
        {
            "format": CHECKPOINT_FORMAT,
            "steps": step,
            "target_tokens": tokens,
            "best_dev_loss": None if best_weights is None else round(best, 4),
            "precision": "bf16" if amp else "fp32",
            "device": str(device),
            "accelerator": torch.cuda.get_device_name(device) if device.type == "cuda" else None,
            "train_seconds": round(wall, 1),
            "gpu_hours": round(wall / 3600, 4) if device.type == "cuda" else 0.0,
            "environment": environment(),
            "git_commit": git_commit(work_dir),
            "log": log,
        }
    )
    for name in ("prepare", "encode"):
        if (data_dir / f"{name}.json").is_file():
            run_record[name] = read_json(data_dir / f"{name}.json")
    run_record["last"] = save_checkpoint(
        work_dir / "last.pt", model.state_dict(), config, run_record, step, model_args
    )
    if best_weights is not None:
        run_record["best"] = save_checkpoint(
            work_dir / "best.pt", best_weights, config, run_record, best_step, model_args
        )
    write_json(work_dir / "run.json", run_record)
    return run_record
