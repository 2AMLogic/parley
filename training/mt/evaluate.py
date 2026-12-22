"""Score a checkpoint with chrF and BLEU, and measure how fast it translates on a CPU."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import torch
from sacrebleu.metrics import BLEU, CHRF

from training.mt import data
from training.mt.common import (
    MtError,
    environment,
    git_commit,
    read_json,
    register_root,
    sha256_file,
    write_json,
)
from training.mt.config import Config, gate, load_documents
from training.mt.corpora import TEST_SETS
from training.mt.translate import Translator

UN_TEST = "un-test"


def pairs_from_files(src_file: Path, tgt_file: Path) -> tuple[list[str], list[str]]:
    """Normalised source and reference lines of two aligned files."""
    srcs, refs = [], []
    for src_line, ref_line, _ in data.aligned(src_file, tgt_file, None):
        srcs.append(data.normalize(src_line))
        refs.append(data.normalize(ref_line))
    return srcs, refs


def _un_test(config: Config, work_dir: Path) -> tuple[list[str], list[str], dict[str, Any]]:
    recipe = TEST_SETS[UN_TEST]
    if recipe["source"] not in config.sources:
        raise MtError(
            f"eval.test_set '{UN_TEST}' needs {recipe['source']} among the config's sources"
        )
    texts = recipe["texts"]
    data_dir = work_dir / "data"
    parts = data.fetch(texts, data_dir / "downloads")
    files = {lang: data_dir / "raw" / f"{UN_TEST}.{lang}" for lang in texts.members}
    data.extract(parts, {texts.members[lang]: path for lang, path in files.items()})
    srcs, refs = pairs_from_files(files[config.src], files[config.tgt])
    used = (config.src, config.tgt)
    return (
        srcs,
        refs,
        {
            "name": recipe["name"],
            "source": recipe["source"],
            "pairs": len(srcs),
            "sha256": {lang: sha256_file(path) for lang, path in files.items() if lang in used},
        },
    )


def _manifest_test(config: Config, path: Path) -> tuple[list[str], list[str], dict[str, Any]]:
    """A test set described by a manifest that names an accepted source and a file per language."""
    documents = load_documents(path)
    gate(path, documents, register_root(path.parent))
    if len(documents) != 1 or not isinstance(documents[0][1], dict):
        raise MtError(f"{path} must hold exactly one YAML document describing the test set")
    manifest = documents[0][1]
    name, files = manifest.get("name"), manifest.get("files")
    if not isinstance(name, str) or not name.strip() or not isinstance(files, dict):
        raise MtError(f"{path} needs a 'name' and 'files' holding a path for each language")
    for lang in (config.src, config.tgt):
        if not isinstance(files.get(lang), str):
            raise MtError(f"{path} lists no file for language {lang!r}")
    paths = {lang: path.parent / files[lang] for lang in (config.src, config.tgt)}
    srcs, refs = pairs_from_files(paths[config.src], paths[config.tgt])
    provenance = {
        "name": name,
        "pairs": len(srcs),
        "sha256": {lang: sha256_file(f) for lang, f in paths.items()},
    }
    if isinstance(manifest.get("source"), str):
        provenance["source"] = manifest["source"]
    return srcs, refs, provenance


def test_set(config: Config, work_dir: Path) -> tuple[list[str], list[str], dict[str, Any]]:
    """The evaluation pairs and a record of where they came from."""
    setting = config.evaluation["test_set"]
    if setting == "heldout":
        path = work_dir / "data" / "test.tsv"
        if not path.is_file():
            raise MtError(f"{path} is missing: run the prepare stage first")
        lines = path.read_text(encoding="utf-8").splitlines()
        pairs = [line.split("\t") for line in lines]
        return (
            [pair[0] for pair in pairs],
            [pair[1] for pair in pairs],
            {"name": "held-out test split", "pairs": len(pairs), "sha256": sha256_file(path)},
        )
    if setting == UN_TEST:
        return _un_test(config, work_dir)
    return _manifest_test(config, Path(setting["manifest"]))


def score(hypotheses: list[str], references: list[str]) -> dict[str, Any]:
    """Corpus chrF and BLEU, with the signatures of the metric settings that produced them."""
    if len(hypotheses) != len(references):
        raise MtError(f"{len(hypotheses)} hypotheses for {len(references)} references")
    bleu, chrf = BLEU(), CHRF()
    bleu_score = bleu.corpus_score(hypotheses, [references])
    chrf_score = chrf.corpus_score(hypotheses, [references])
    return {
        "bleu": round(bleu_score.score, 2),
        "bleu_signature": str(bleu.get_signature()),
        "chrf": round(chrf_score.score, 2),
        "chrf_signature": str(chrf.get_signature()),
    }


def cpu_latency(translator: Translator, sentences: list[str], threads: int) -> dict[str, Any]:
    """Milliseconds to translate one sentence at a time on a CPU with ``threads`` threads."""
    was = torch.get_num_threads()
    torch.set_num_threads(threads)
    try:
        for sentence in sentences[:5]:
            translator([sentence], 1)
        samples = []
        for sentence in sentences:
            started = time.perf_counter()
            translator([sentence], 1)
            samples.append((time.perf_counter() - started) * 1000)
    finally:
        torch.set_num_threads(was)
    if not samples:
        return {"sentences": 0, "threads": threads}
    ordered = sorted(samples)
    return {
        "sentences": len(ordered),
        "threads": threads,
        "mean_ms": round(sum(ordered) / len(ordered), 1),
        "p50_ms": round(ordered[len(ordered) // 2], 1),
        "p95_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 1),
    }


def baseline_record(checkpoint: Path, quantization: dict[str, Any]) -> dict[str, Any]:
    """The record of the checkpoint ``quantization`` was made from, which must sit beside it."""
    source = checkpoint.parent / quantization["from_checkpoint"]["file"]
    record = source.with_suffix(".metrics.json")
    if not record.is_file():
        raise MtError(
            f"{record} is missing: run `python -m training.mt evaluate --checkpoint {source}` "
            f"before {checkpoint.name}, so its gap to {source.name} can be taken"
        )
    return read_json(record)


def gap(record: dict[str, Any], baseline: dict[str, Any], *, checkpoint: Path) -> dict[str, float]:
    """``record``'s chrF and BLEU less those of ``baseline``, to two decimals.

    ``baseline`` must score the checkpoint the one at ``checkpoint`` was quantized from, on the
    same test set, with the same decoding and metric settings; otherwise this refuses and names
    what to run first.
    """
    from_ = record["quantization"]["from_checkpoint"]
    theirs, mine = baseline.get("scores") or {}, record["scores"]
    differences = []
    if (baseline.get("checkpoint") or {}).get("sha256") != from_["sha256"]:
        differences.append(f"it scores a checkpoint other than {from_['file']}")
    if baseline.get("test_set") != record["test_set"]:
        differences.append("it was made on another test set")
    if baseline.get("decoding") != record["decoding"]:
        differences.append(f"it used other decoding ({baseline.get('decoding')!r})")
    for metric in ("bleu", "chrf"):
        if theirs.get(f"{metric}_signature") != mine[f"{metric}_signature"]:
            differences.append(f"its {metric.upper()} was computed with other settings")
    if differences:
        source = checkpoint.parent / from_["file"]
        raise MtError(
            f"the record of {from_['file']} cannot be compared with this one: "
            + "; ".join(differences)
            + f". Run `python -m training.mt evaluate --checkpoint {source}` first, then "
            f"{checkpoint.name} again"
        )
    return {metric: round(mine[metric] - theirs[metric], 2) for metric in ("bleu", "chrf")}


def evaluate(
    checkpoint: Path,
    *,
    work_dir: Path | None = None,
    device_name: str | None = None,
    with_latency: bool = True,
) -> dict[str, Any]:
    """Score ``checkpoint``; write ``<checkpoint>.metrics.json`` and the hypotheses beside it.

    A quantized checkpoint goes through exactly the same test set, decoding and scoring, and
    its record also says how it was quantized and how far its scores are behind the record of
    the checkpoint it was made from.
    """
    device = torch.device(device_name or ("cuda" if torch.cuda.is_available() else "cpu"))
    translator = Translator.from_checkpoint(checkpoint, device)
    config = translator.config
    work_dir = work_dir if work_dir is not None else checkpoint.parent
    srcs, refs, provenance = test_set(config, work_dir)
    quantization = translator.state.get("quantization")
    baseline = baseline_record(checkpoint, quantization) if quantization else None
    started = time.perf_counter()
    hypotheses = translator(srcs, config.evaluation["batch_sentences"])
    metrics: dict[str, Any] = {
        "run": config.name,
        "direction": config.raw["direction"],
        "checkpoint": {
            "file": checkpoint.name,
            "sha256": sha256_file(checkpoint),
            "bytes": checkpoint.stat().st_size,
        },
        "parameters": translator.model.parameter_count(),
        "decoding": "greedy",
        "test_set": provenance,
        "translate_seconds": round(time.perf_counter() - started, 1),
        "scores": score(hypotheses, refs),
        "git_commit": git_commit(work_dir),
        "environment": environment(),
    }
    if quantization:
        metrics["quantization"] = quantization
        metrics["gap"] = gap(metrics, baseline, checkpoint=checkpoint)
    count = config.evaluation["latency_sentences"]
    if with_latency and count > 0:
        cpu = Translator.from_checkpoint(checkpoint, torch.device("cpu"))
        metrics["cpu_latency"] = cpu_latency(
            cpu, srcs[:count], config.evaluation["latency_threads"]
        )
    write_json(checkpoint.parent / f"{checkpoint.stem}.metrics.json", metrics)
    hypotheses_path = checkpoint.parent / f"{checkpoint.stem}.hypotheses.txt"
    hypotheses_path.write_text("\n".join(hypotheses) + "\n", encoding="utf-8")
    return metrics
