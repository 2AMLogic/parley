"""Model cards and the baseline table, written from run records so the numbers cannot drift.

A card starts with its YAML front matter, which names the Parley release the model was trained
on, or says that none was used and lists its sources: the rule ``release.versioning`` checks.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from release import versioning
from training.mt import quantize, ternary
from training.mt.common import MtError, read_json, register_root
from training.mt.config import Config, load_register_at

UN_SOURCE = "un-parallel-corpus"
UN_ACKNOWLEDGEMENT = (
    "The United Nations is the source of the information in the United Nations Parallel Corpus "
    "and is acknowledged here as that source, as its disclaimer asks."
)
WEIGHTS_LICENCE = "CC-BY 4.0 (LICENSES/CC-BY-4.0.txt)"
CODE_LICENCE = "Apache-2.0 (LICENSE)"
CHECKPOINT = "best"
FLOAT32 = "float32"
NOT_MEASURED = "Not evaluated yet: run `python -m training.mt evaluate` on this run's checkpoint."


def _metrics(run_dir: Path, checkpoint: str) -> dict[str, Any] | None:
    path = run_dir / f"{checkpoint}.metrics.json"
    return read_json(path) if path.is_file() else None


def _source_lines(config: Config, register) -> list[str]:
    lines = []
    for ref in config.sources:
        source = register.get(ref)
        if source is None:
            raise MtError(f"{ref!r} is not in the register, so the card cannot describe it")
        lines.append(
            f"- **{source.name}**, version {source.version}: {source.licence}. <{source.url}>"
        )
        if ref == UN_SOURCE:
            lines.append(f"  - {UN_ACKNOWLEDGEMENT}")
    return lines


def _evaluation_lines(metrics: dict[str, Any] | None) -> list[str]:
    if metrics is None:
        return [NOT_MEASURED]
    test, scores = metrics["test_set"], metrics["scores"]
    lines = [
        f"- **Test set:** {test['name']} ({test['pairs']} pairs).",
        f"- **chrF:** {scores['chrf']} (`{scores['chrf_signature']}`)",
        f"- **BLEU:** {scores['bleu']} (`{scores['bleu_signature']}`)",
        "- **Decoding:** greedy.",
    ]
    latency = metrics.get("cpu_latency") or {}
    if latency.get("sentences"):
        lines.append(
            f"- **CPU latency, one sentence at a time** ({latency['threads']} threads, "
            f"{latency['sentences']} sentences): median {latency['p50_ms']} ms, "
            f"95th percentile {latency['p95_ms']} ms."
        )
    else:
        lines.append("- **CPU latency:** not measured for this run.")
    return lines


def _limit_lines(run: dict[str, Any], config: Config) -> list[str]:
    limits = [*config.known_limits, "Decoding is greedy, with no beam search."]
    if config.evaluation["test_set"] in ("heldout", "un-test"):
        limits.append(
            "The test set is formal text like the training corpora; conversation is not measured."
        )
    if run.get("init_from") is None:
        limits.append(
            "No Parley conversation pairs were used: the model has not been fine-tuned on them."
        )
    return [f"- {limit}" for limit in limits]


def _reproduce_lines(run: dict[str, Any], config: Config, checkpoint: str) -> list[str]:
    steps = (
        [f"python -m training.mt all --config {run['config_file']}"]
        if run.get("config_file")
        else ["See training/mt/README.md."]
    )
    run_path = f"training/mt/.work/{config.name}/{checkpoint}.pt"
    steps.append(f"python -m training.mt evaluate --checkpoint {run_path}")
    return [f"    {step}" for step in steps]


def model_card(run_dir: Path, *, checkpoint: str = CHECKPOINT, root: Path | None = None) -> str:
    """The model card of the run in ``run_dir``, as Markdown."""
    run = read_json(run_dir / "run.json")
    config = Config.from_record(run["config"])
    register = load_register_at(root if root is not None else register_root(run_dir))
    settings = config.model
    saved = run.get(checkpoint) or run.get("last") or {}
    prepare = run.get("prepare") or {}
    pairs, dropped = prepare.get("pairs") or {}, prepare.get("dropped") or {}
    counts = ", ".join(f"{split} {pairs.get(split, 0):,}" for split in ("train", "dev", "test"))
    rejects = ", ".join(f"{reason} {count:,}" for reason, count in sorted(dropped.items()))
    digests = "; ".join(
        f"`{name}` {value[:12]}" for name, value in (prepare.get("sha256") or {}).items()
    )
    versions = run.get("environment") or {}
    lines = [
        *versioning.front_matter(config.dataset, config.sources).splitlines(),
        "",
        f"# Model card: {config.name}",
        "",
        "## Summary",
        "",
        f"A small text translation model for {config.src} → {config.tgt}, trained only on sources "
        "the Parley licence rule accepts. It is a bootstrap model: no Parley conversation pairs "
        "went into it.",
        "",
        "## Model details",
        "",
        f"- **Direction:** {config.src} → {config.tgt}",
        f"- **Architecture:** pre-norm transformer, {settings['layers']} encoder + decoder layers, "
        f"d_model {settings['d_model']}, {settings['heads']} heads, d_ff {settings['d_ff']}, "
        f"shared byte-level BPE vocabulary of {run['vocabulary_size']} tokens",
        f"- **Parameters:** {run['parameters']:,}",
        f"- **Checkpoint:** `{saved.get('file', checkpoint + '.pt')}`, "
        f"step {saved.get('step', '?')}, sha256 `{saved.get('sha256', '?')}`",
        f"- **Weights licence:** {WEIGHTS_LICENCE}; training code {CODE_LICENCE}",
        f"- **Training seed:** {config.seed}",
        "",
        "## Training data",
        "",
        *_source_lines(config, register),
        f"- **Pairs after cleaning:** {counts}.",
        f"- **Dropped while cleaning:** {rejects}.",
        f"- **Digests of the split files:** {digests}"
        if digests
        else "- **Digests:** not recorded.",
        "",
        "## Training run",
        "",
        f"- **Steps:** {run.get('steps', 0):,} on {run.get('target_tokens', 0):,} target tokens",
        f"- **Device:** {run.get('accelerator') or run.get('device')} in {run.get('precision')}",
        f"- **Time:** {run.get('train_seconds', '?')} s ({run.get('gpu_hours', 0)} GPU hours)",
        f"- **Best dev cross-entropy:** {run.get('best_dev_loss')}",
        f"- **Code:** commit `{run.get('git_commit') or 'unknown'}`, "
        f"torch {versions.get('torch')}, tokenizers {versions.get('tokenizers')}, "
        f"sacrebleu {versions.get('sacrebleu')}",
    ]
    if run.get("ternary"):
        record = run["ternary"]
        route = (
            "trained from scratch"
            if record["init_from"] is None
            else f"learned by quantization-aware training from run `{record['init_from']['run']}`"
        )
        lines.append(
            f"- **Weights:** ternary (-1, 0 or +1 times a scale) in the "
            f"{len(record['ternary_tensors'])} attention and feed-forward matrices, "
            f"{record['scales']}, {route}; {ternary.FULL_PRECISION} stay float32"
        )
    if run.get("init_from"):
        init = run["init_from"]
        lines.append(
            f"- **Initialised from:** run `{init['run']}`, "
            f"checkpoint sha256 `{init['checkpoint_sha256']}`"
        )
    lines += [
        "",
        "## Evaluation",
        "",
        *_evaluation_lines(_metrics(run_dir, checkpoint)),
        "",
        "## Known limits",
        "",
        *_limit_lines(run, config),
        "",
        "## How to reproduce",
        "",
        "From the repository root, with the `mt` dependency group installed ",
        "(`python -m pip install --group mt .`):",
        "",
        *_reproduce_lines(run, config, checkpoint),
        "",
        "## Licence and attribution",
        "",
        f"- Weights: {WEIGHTS_LICENCE}. Code: {CODE_LICENCE}.",
        "- No output of an outside model was used to make or clean any data (CLAUDE.md rule 3).",
    ]
    for ref in config.sources:
        source = register.get(ref)
        if source is not None:
            lines.append(f"- {source.name}: {source.licence_statement}")
            if source.citation is not None:
                lines.append(f"  - Citation: {source.citation}")
    lines.append("")
    return "\n".join(lines)


def baseline(run_dirs: list[Path], *, checkpoint: str = CHECKPOINT) -> str:
    """One Markdown table row per run: parameters, steps, chrF, BLEU, CPU latency and GPU hours."""
    head = (
        "| Run | Direction | Parameters | Steps | chrF | BLEU | CPU median | GPU hours | Test set |"
    )
    rule = "|---|---|---:|---:|---:|---:|---:|---:|---|"
    rows = []
    for run_dir in run_dirs:
        run = read_json(run_dir / "run.json")
        config = Config.from_record(run["config"])
        metrics = _metrics(run_dir, checkpoint) or {}
        latency = metrics.get("cpu_latency") or {}
        scores = metrics.get("scores") or {}
        test = (metrics.get("test_set") or {}).get("name", "—")
        median = f"{latency['p50_ms']} ms" if latency.get("sentences") else "—"
        rows.append(
            f"| {config.name} | {config.src} → {config.tgt} | {run['parameters']:,} | "
            f"{run.get('steps', 0):,} | {scores.get('chrf', '—')} | {scores.get('bleu', '—')} | "
            f"{median} | {run.get('gpu_hours', 0)} | {test} |"
        )
    return "\n".join([head, rule, *rows]) + "\n"


def _precision(metrics: dict[str, Any]) -> str:
    """What a record's checkpoint stores its weights as, read from its quantization record."""
    quantization = metrics.get("quantization")
    if not quantization:
        return FLOAT32
    if quantization["method"] == ternary.METHOD:
        return ternary.label(quantization["group_size"])
    return quantize.label(quantization["bits"], quantization["group_size"])


def _order(path: Path, metrics: dict[str, Any]) -> tuple:
    """Float32 checkpoints first, then the finer precisions before the coarser ones."""
    quantization = metrics.get("quantization")
    if not quantization:
        return (0, 0, 0, path.name)
    return (1, -quantization["bits"], -(quantization["group_size"] or 0), path.name)


def results(run_dirs: list[Path]) -> str:
    """One Markdown table row per evaluated checkpoint, from its metrics record.

    Each row gives the precision, the size in bytes, chrF, BLEU, their gap to the checkpoint it
    was quantized from and the CPU median latency, all as the records have them.
    """
    head = (
        "| Run | Direction | Precision | Checkpoint | Size (bytes) | chrF | BLEU | Δ chrF |"
        " Δ BLEU | CPU median |"
    )
    rule = "|---|---|---|---|---:|---:|---:|---:|---:|---:|"
    rows = []
    for run_dir in run_dirs:
        records = sorted(
            ((read_json(path), path) for path in run_dir.glob("*.metrics.json")),
            key=lambda record: _order(record[1], record[0]),
        )
        for metrics, _ in records:
            scores = metrics.get("scores") or {}
            gap = metrics.get("gap") or {}
            latency = metrics.get("cpu_latency") or {}
            checkpoint = metrics.get("checkpoint") or {}
            median = f"{latency['p50_ms']} ms" if latency.get("sentences") else "—"
            size = f"{checkpoint['bytes']:,}" if "bytes" in checkpoint else "—"
            deltas = [
                f"{gap[metric]:+.2f}" if metric in gap else "—" for metric in ("chrf", "bleu")
            ]
            rows.append(
                f"| {metrics['run']} | {' → '.join(metrics['direction'].split('-'))} | "
                f"{_precision(metrics)} | {checkpoint.get('file', '—')} | {size} | "
                f"{scores.get('chrf', '—')} | {scores.get('bleu', '—')} | "
                f"{deltas[0]} | {deltas[1]} | {median} |"
            )
    return "\n".join([head, rule, *rows]) + "\n"
