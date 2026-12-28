"""The whole pipeline end to end on a synthetic corpus, and the rules it enforces."""

import math
import re
import shutil
import threading
from pathlib import Path

import pytest
import torch
import yaml

from release import versioning
from tests.training.support import (
    CHECKPOINT_KEYS,
    CONFIG,
    corpus,
    install_register,
    merged,
    write_config,
)
from training.mt import backtranslate, card, data, evaluate, quantize, train, vocabulary
from training.mt.__main__ import main
from training.mt.common import CHECKPOINT_FORMAT, MtError, read_json, sha256_file, write_json
from training.mt.config import Config, load
from training.mt.model import TinyTransformer
from training.mt.ternary import TernaryLinear
from training.mt.translate import Translator


def run_pipeline(
    tmp_path: Path, name: str = "tiny-en-es", *, recipes=None, **settings
) -> tuple[Config, Path]:
    """prepare, vocab, encode and train on the synthetic corpus; the config and run directory."""
    recipes = corpus(tmp_path) if recipes is None else recipes
    overrides = {"name": name} if name != CONFIG["name"] else {}
    overrides.update(settings)
    config = load(write_config(tmp_path, merged(CONFIG, **overrides) if overrides else None))
    work = tmp_path / name
    data.prepare(config, work, recipes)
    vocabulary.train(
        work / "data" / "train.tsv",
        config.vocab["size"],
        config.vocab["sample_pairs"],
        work / vocabulary.VOCABULARY_FILE,
    )
    train.encode(config, work)
    train.run(config, work, "cpu")
    return config, work


def architecture_of(model: TinyTransformer) -> dict:
    """The architecture a model was built with, read from its modules rather than its arguments."""
    layer = model.encoder[0]
    query = layer.self_attention.query
    return {
        "vocab_size": model.embed.num_embeddings,
        "d_model": model.d_model,
        "layers": len(model.encoder),
        "heads": layer.self_attention.heads,
        "d_ff": layer.feed_forward.layers[0].out_features,
        "dropout": model.dropout.p,
        "ternary": isinstance(query, TernaryLinear),
        "ternary_group_size": getattr(query, "group_size", None),
    }


def test_train_evaluate_and_write_a_model_card(tmp_path: Path):
    install_register(tmp_path)
    config, work = run_pipeline(tmp_path)
    run = read_json(work / "run.json")
    assert run["steps"] == 5 and run["sources"] == ["europarl"]
    assert run["gpu_hours"] == 0.0 and run["accelerator"] is None
    assert run["best"]["step"] == 5 and (work / "best.pt").is_file()
    state = torch.load(work / "best.pt", weights_only=True)
    size = vocabulary.load(work / vocabulary.VOCABULARY_FILE).get_vocab_size()
    assert set(state) == CHECKPOINT_KEYS and state["version"] == 1
    assert state["model_args"] == {"vocab_size": size, **config.model}
    rebuilt, _ = train.load_checkpoint(work / "best.pt")
    assert architecture_of(rebuilt) == state["model_args"]
    assert run["prepare"]["sources"] == ["europarl"] and run["encode"]["train"]["pairs"] > 0
    assert run["config_file"] == "config.yml"
    metrics = evaluate.evaluate(work / "best.pt", work_dir=work, with_latency=False)
    assert metrics["test_set"]["pairs"] == run["prepare"]["pairs"]["test"]
    assert 0 <= metrics["scores"]["chrf"] <= 100 and 0 <= metrics["scores"]["bleu"] <= 100
    assert "tok:13a" in metrics["scores"]["bleu_signature"]
    assert metrics["checkpoint"]["sha256"] == sha256_file(work / "best.pt")
    assert (
        len((work / "best.hypotheses.txt").read_text(encoding="utf-8").splitlines())
        == metrics["test_set"]["pairs"]
    )
    text = card.model_card(work)
    assert text.startswith(
        "---\n"
        "license: cc-by-4.0\n"
        "parley-dataset: none\n"
        "parley-sources:\n"
        "- europarl\n"
        "---\n"
        "\n"
        "# Model card: tiny-en-es\n"
    )
    assert versioning.card_problems(text) == []
    assert "Europarl" in text and "**chrF:**" in text and "## Known limits" in text
    assert "`python -m pip install --group mt .`" in text
    assert "| tiny-en-es | en → es |" in card.baseline([work])


def test_a_model_card_cites_only_the_sources_that_have_a_citation(tmp_path: Path):
    register = yaml.safe_load(install_register(tmp_path).read_text(encoding="utf-8"))
    records = register["sources"]
    records["europarl"].pop("citation", None)
    (tmp_path / "sources.yml").write_text(yaml.safe_dump(register), encoding="utf-8")
    work = tmp_path / "cited-en-es"
    work.mkdir()
    config = merged(CONFIG, name=work.name, sources=["un-parallel-corpus", "europarl"])
    config = load(write_config(tmp_path, config))
    write_json(work / "run.json", {"config": config.raw, "vocabulary_size": 300, "parameters": 1})

    text = card.model_card(work)

    _, attribution = text.split("(CLAUDE.md rule 3).\n")
    united_nations, europarl = records["un-parallel-corpus"], records["europarl"]
    assert attribution.splitlines() == [
        f"- UN Parallel Corpus: {united_nations['licence_statement']}",
        f"  - Citation: {united_nations['citation']}",
        f"- Europarl: {europarl['licence_statement']}",
    ]


@pytest.mark.parametrize("name", ["parley", "0123"])
def test_a_model_card_names_the_parley_release_its_pairs_came_from(tmp_path: Path, name: str):
    install_register(tmp_path)
    release = {"name": name, "version": "0.1.0"}
    work = tmp_path / "parley-en-es"
    work.mkdir()
    config = load(write_config(tmp_path, merged(CONFIG, name=work.name, dataset=release)))
    write_json(work / "run.json", {"config": config.raw, "vocabulary_size": 300, "parameters": 1})

    text = card.model_card(work)

    _, header, body = text.split("---\n", 2)
    assert yaml.safe_load(header)["parley-dataset"] == release
    assert f"This run used Parley release `{name}` version `0.1.0`." in body
    assert "no parley" not in body.lower()
    assert "bootstrap" not in body.lower()
    assert versioning.card_problems(text) == []


def test_a_run_made_before_the_dataset_key_still_loads(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path, train={"max_steps": 1})
    run = read_json(work / "run.json")
    del run["config"]["dataset"]
    write_json(work / "run.json", run)
    state = torch.load(work / "best.pt", weights_only=True)
    del state["config"]["dataset"]
    torch.save(state, work / "best.pt")

    assert "parley-dataset: none\n" in card.model_card(work)
    assert "| tiny-en-es | en → es |" in card.baseline([work])
    translator = Translator.from_checkpoint(work / "best.pt", torch.device("cpu"))
    assert translator.config.dataset is None


def test_a_training_step_runs_under_bf16_autocast_on_the_cpu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    install_register(tmp_path)
    monkeypatch.setattr(train, "uses_bf16", lambda device: True)
    _, work = run_pipeline(tmp_path, train={"max_steps": 1})
    run = read_json(work / "run.json")
    losses = [entry["loss"] for entry in run["log"] if "loss" in entry]
    assert run["steps"] == 1 and run["precision"] == "bf16"
    assert len(losses) == 1 and math.isfinite(losses[0])


def test_a_non_default_architecture_is_rebuilt_from_its_checkpoint(tmp_path: Path):
    install_register(tmp_path)
    settings = {"d_model": 48, "layers": 2, "heads": 3, "d_ff": 80, "dropout": 0.0}
    _, work = run_pipeline(tmp_path, "wide-en-es", model=settings)
    size = vocabulary.load(work / vocabulary.VOCABULARY_FILE).get_vocab_size()
    state = torch.load(work / "best.pt", weights_only=True)
    assert state["model_args"] == {
        "vocab_size": size,
        **settings,
        "ternary": False,
        "ternary_group_size": None,
    }
    rebuilt, reloaded = train.load_checkpoint(work / "best.pt")
    assert architecture_of(rebuilt) == reloaded["model_args"]
    translator = Translator.from_checkpoint(work / "best.pt", torch.device("cpu"))
    assert len(translator(["the house is very big"])) == 1


def test_a_checkpoint_from_an_earlier_run_still_loads(tmp_path: Path):
    arguments = {
        "vocab_size": 40,
        "d_model": 16,
        "layers": 1,
        "heads": 2,
        "d_ff": 32,
        "dropout": 0.0,
    }
    trained = TinyTransformer(**arguments)
    torch.save(
        {
            "format": CHECKPOINT_FORMAT,
            "version": 1,
            "step": 7,
            "model_args": arguments,
            "model": trained.state_dict(),
            "vocabulary_sha256": "0" * 64,
            "config": CONFIG,
            "sources": ["europarl"],
            "run": {"vocabulary_sha256": "0" * 64, "vocabulary_size": 40},
        },
        tmp_path / "best.pt",
    )
    model, state = train.load_checkpoint(tmp_path / "best.pt")
    assert state["step"] == 7 and state["model_args"] == arguments
    assert architecture_of(model) == {**arguments, "ternary": False, "ternary_group_size": None}
    for name, tensor in trained.state_dict().items():
        assert torch.equal(tensor, state["model"][name])


def test_the_same_inputs_give_the_same_checkpoint(tmp_path: Path):
    install_register(tmp_path)
    _, first = run_pipeline(tmp_path, "one")
    _, second = run_pipeline(tmp_path, "two")

    def losses(run):
        return [
            (e["step"], e.get("loss"), e.get("dev_loss"))
            for e in read_json(run / "run.json")["log"]
        ]

    assert losses(first) == losses(second)
    one = torch.load(first / "best.pt", weights_only=True)["model"]
    two = torch.load(second / "best.pt", weights_only=True)["model"]
    assert one.keys() == two.keys()
    assert all(torch.equal(one[name], two[name]) for name in one)


def test_cpu_latency_is_measured_one_sentence_at_a_time(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path, eval={"latency_sentences": 3, "latency_threads": 2})
    metrics = evaluate.evaluate(
        work / "best.pt",
        work_dir=work,
        device_name="cpu",
        with_latency=True,
    )
    assert metrics["cpu_latency"]["sentences"] >= 1
    assert metrics["cpu_latency"]["p50_ms"] > 0
    assert metrics["cpu_latency"] == {
        "sentences": 3,
        "threads": 2,
        **{key: metrics["cpu_latency"][key] for key in ("mean_ms", "p50_ms", "p95_ms")},
    }


def test_translate_keeps_the_order_and_blank_lines(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path)
    translator = Translator.from_checkpoint(work / "best.pt", torch.device("cpu"))
    assert translator(["the house is very big", "", "hola"])[1] == ""
    assert len(translator(["uno", "dos", "", "tres"])) == 4


def test_a_trained_checkpoint_stores_the_tied_matrix_once(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path)
    for name in ("best.pt", "last.pt"):
        model = torch.load(work / name, weights_only=True)["model"]
        assert model["embed.weight"].data_ptr() == model["head.weight"].data_ptr(), name


def test_quantized_checkpoints_are_scored_exactly_like_the_float32_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path)
    baseline = evaluate.evaluate(work / "best.pt", work_dir=work, with_latency=False)
    assert baseline["checkpoint"] == {
        "file": "best.pt",
        "sha256": sha256_file(work / "best.pt"),
        "bytes": (work / "best.pt").stat().st_size,
    }
    assert "quantization" not in baseline and "gap" not in baseline
    assert "git_commit" in baseline and baseline["environment"]["torch"] == torch.__version__
    int8 = quantize.quantize_checkpoint(work / "best.pt", 8)
    int4 = quantize.quantize_checkpoint(work / "best.pt", 4, group_size=16)
    assert int4["bytes"] < int8["bytes"] < baseline["checkpoint"]["bytes"]
    records = {}
    for written, bits, group in ((int8, 8, None), (int4, 4, 16)):
        path = work / written["file"]
        record = evaluate.evaluate(path, work_dir=work, with_latency=False)
        assert record["checkpoint"] == {
            "file": written["file"],
            "sha256": written["sha256"],
            "bytes": written["bytes"],
        }
        assert record["run"] == baseline["run"] and record["direction"] == baseline["direction"]
        assert record["test_set"] == baseline["test_set"]
        assert record["decoding"] == baseline["decoding"]
        for metric in ("bleu", "chrf"):
            signature = f"{metric}_signature"
            assert record["scores"][signature] == baseline["scores"][signature]
        assert record["quantization"] == {
            "method": "round-to-nearest",
            "bits": bits,
            "group_size": group,
            "from_checkpoint": {"file": "best.pt", "sha256": baseline["checkpoint"]["sha256"]},
            "tensors": record["quantization"]["tensors"],
        }
        assert record["gap"] == {
            metric: round(record["scores"][metric] - baseline["scores"][metric], 2)
            for metric in ("bleu", "chrf")
        }
        assert record["git_commit"] == baseline["git_commit"]
        assert record["environment"] == baseline["environment"]
        assert read_json(work / f"{path.stem}.metrics.json") == record
        assert (work / f"{path.stem}.hypotheses.txt").is_file()
        records[written["file"]] = record
    translator = Translator.from_checkpoint(work / "best.int8.pt", torch.device("cpu"))
    assert len(translator(["the house is very big"])) == 1
    provenance = backtranslate.backtranslate(
        work / "best.int8.pt",
        monolingual(tmp_path, language="en"),
        tmp_path / "synthetic",
        device_name="cpu",
    )
    assert provenance["model"]["checkpoint_sha256"] == int8["sha256"]
    assert provenance["synthetic_side"] == "es"
    table = card.results([work])
    head = "| Run | Direction | Precision | Checkpoint | Size (bytes) | chrF | BLEU |"
    lines = table.splitlines()
    assert len(lines) == 5 and lines[0].startswith(head) and lines[1].startswith("|---")
    scores = baseline["scores"]
    assert lines[2] == (
        f"| tiny-en-es | en → es | float32 | best.pt | {baseline['checkpoint']['bytes']:,} | "
        f"{scores['chrf']} | {scores['bleu']} | — | — | — |"
    )
    for line, (written, precision) in zip(
        lines[3:], ((int8, "int8"), (int4, "int4-g16")), strict=True
    ):
        record = records[written["file"]]
        scores, gap = record["scores"], record["gap"]
        assert line == (
            f"| tiny-en-es | en → es | {precision} | {written['file']} | {written['bytes']:,} | "
            f"{scores['chrf']} | {scores['bleu']} | {gap['chrf']:+.2f} | {gap['bleu']:+.2f} | — |"
        )
    assert main(["results", "--run-dir", str(work)]) == 0
    assert capsys.readouterr().out == table


def test_the_gap_needs_a_record_of_the_float32_checkpoint_scored_the_same_way(
    tmp_path: Path,
):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path)
    quantize.quantize_checkpoint(work / "best.pt", 8)
    with pytest.raises(MtError, match=rf"evaluate --checkpoint {re.escape(str(work / 'best.pt'))}"):
        evaluate.evaluate(work / "best.int8.pt", work_dir=work, with_latency=False)
    assert not (work / "best.int8.metrics.json").exists()
    evaluate.evaluate(work / "best.pt", work_dir=work, with_latency=False)
    record = read_json(work / "best.metrics.json")
    record["test_set"]["sha256"] = "0" * 64
    write_json(work / "best.metrics.json", record)
    with pytest.raises(MtError, match="another test set"):
        evaluate.evaluate(work / "best.int8.pt", work_dir=work, with_latency=False)
    assert not (work / "best.int8.metrics.json").exists()


def metrics_record(**overrides) -> dict:
    """A metrics record as ``evaluate`` writes one, ``overrides`` replacing its sections."""
    record = {
        "run": "tiny-en-es",
        "direction": "en-es",
        "checkpoint": {"file": "best.pt", "sha256": "a" * 64, "bytes": 100},
        "decoding": "greedy",
        "test_set": {"name": "held-out test split", "pairs": 3, "sha256": "c" * 64},
        "scores": {
            "bleu": 10.0,
            "bleu_signature": "nrefs:1",
            "chrf": 20.0,
            "chrf_signature": "nc:6",
        },
    }
    record.update(overrides)
    return record


def quantized_record(**overrides) -> dict:
    return metrics_record(
        checkpoint={"file": "best.int8.pt", "sha256": "b" * 64, "bytes": 25},
        scores={"bleu": 9.5, "bleu_signature": "nrefs:1", "chrf": 19.0, "chrf_signature": "nc:6"},
        quantization={"from_checkpoint": {"file": "best.pt", "sha256": "a" * 64}},
        **overrides,
    )


def test_the_gap_is_the_scores_less_the_baseline_scores():
    assert evaluate.gap(quantized_record(), metrics_record(), checkpoint=Path("runs/q.pt")) == {
        "chrf": -1.0,
        "bleu": -0.5,
    }


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (
            {"checkpoint": {"file": "best.pt", "sha256": "d" * 64, "bytes": 100}},
            "other than best.pt",
        ),
        (
            {"test_set": {"name": "held-out test split", "pairs": 3, "sha256": "e" * 64}},
            "another test set",
        ),
        ({"decoding": "beam"}, "decoding"),
        (
            {
                "scores": {
                    "bleu": 10.0,
                    "bleu_signature": "tok:intl",
                    "chrf": 20.0,
                    "chrf_signature": "nc:6",
                }
            },
            "BLEU",
        ),
    ],
)
def test_the_gap_is_refused_when_the_records_cannot_be_compared(change: dict, reason: str):
    with pytest.raises(MtError, match=reason) as raised:
        evaluate.gap(
            quantized_record(), metrics_record(**change), checkpoint=Path("runs/best.int8.pt")
        )
    assert "python -m training.mt evaluate --checkpoint runs/best.pt" in str(raised.value)


MONOLINGUAL = {
    "es": ("la casa es muy grande", "gracias"),
    "en": ("the house is very big", "thank you"),
}


def monolingual(tmp_path: Path, source: str = "europarl", language: str = "es") -> Path:
    """A manifest of two ``language`` sentences, the second after a blank line."""
    (tmp_path / "mono.txt").write_text("\n\n".join(MONOLINGUAL[language]) + "\n", encoding="utf-8")
    path = tmp_path / "mono.yml"
    path.write_text(yaml.safe_dump({"source": source, "language": language, "files": ["mono.txt"]}))
    return path


@pytest.mark.parametrize(
    ("direction", "language", "synthetic_side"), [("es-en", "es", "en"), ("en-es", "en", "es")]
)
def test_backtranslation_records_provenance_and_names_the_source(
    tmp_path: Path, direction: str, language: str, synthetic_side: str
):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path, f"tiny-{direction}", direction=direction)
    out = tmp_path / "synthetic"
    manifest = monolingual(tmp_path, language=language)
    provenance = backtranslate.backtranslate(work / "best.pt", manifest, out, device_name="cpu")
    lines = (out / "pairs.tsv").read_text(encoding="utf-8").splitlines()
    assert len(lines) == provenance["pairs"] == 2
    assert lines[0].endswith(f"\t{MONOLINGUAL[language][0]}") and lines[0].split("\t")[0]
    assert provenance["model"]["checkpoint_sha256"] == sha256_file(work / "best.pt")
    assert provenance["model"]["trained_on"] == ["europarl"]
    assert provenance["inputs"] == [
        {"file": "mono.txt", "sha256": sha256_file(tmp_path / "mono.txt"), "lines": 3, "used": 2}
    ]
    assert provenance["language"] == language
    assert provenance["synthetic_side"] == synthetic_side
    described = yaml.safe_load((out / "manifest.yml").read_text(encoding="utf-8"))
    assert described["sources"] == ["europarl"]
    assert described["direction"] == f"{synthetic_side}-{language}"
    assert read_json(out / "provenance.json") == provenance


@pytest.mark.parametrize(("direction", "language"), [("es-en", "es"), ("en-es", "en")])
def test_backtranslation_hands_the_text_to_a_model_that_reads_its_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, direction: str, language: str
):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path, f"tiny-{direction}", direction=direction)
    translate = Translator.__call__
    handed: list[tuple[str, list[str]]] = []

    def recording(self: Translator, sentences: list[str], batch_sentences: int = 32) -> list[str]:
        handed.append((self.config.src, sentences))
        return translate(self, sentences, batch_sentences)

    monkeypatch.setattr(Translator, "__call__", recording)
    backtranslate.backtranslate(
        work / "best.pt",
        monolingual(tmp_path, language=language),
        tmp_path / "synthetic",
        device_name="cpu",
    )

    assert handed == [(language, list(MONOLINGUAL[language]))]


def test_backtranslation_refuses_a_source_the_register_rejects(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path)
    manifest = monolingual(tmp_path, source="paracrawl")
    with pytest.raises(MtError, match="rejected"):
        backtranslate.backtranslate(work / "best.pt", manifest, tmp_path / "no", device_name="cpu")
    assert not (tmp_path / "no").exists()


def test_backtranslation_refuses_a_model_this_pipeline_did_not_train(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path)
    foreign = tmp_path / "foreign.pt"
    torch.save({"model": {}}, foreign)
    with pytest.raises(MtError, match="rule 3"):
        backtranslate.backtranslate(
            foreign, monolingual(tmp_path), tmp_path / "no", device_name="cpu"
        )
    with pytest.raises(MtError, match="rule 3"):
        Translator.from_checkpoint(foreign)


@pytest.mark.parametrize(("direction", "language"), [("en-es", "es"), ("es-en", "en")])
def test_backtranslation_refuses_a_model_that_translates_into_that_language(
    tmp_path: Path, direction: str, language: str
):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path, f"tiny-{direction}", direction=direction)
    out = tmp_path / "no"
    with pytest.raises(MtError, match=f"source language is {language}"):
        backtranslate.backtranslate(
            work / "best.pt", monolingual(tmp_path, language=language), out, device_name="cpu"
        )
    assert not out.exists()


def test_a_manifest_without_its_language_or_files_is_refused(tmp_path: Path):
    install_register(tmp_path)
    (tmp_path / "bad.yml").write_text(yaml.safe_dump({"source": "europarl", "language": "fr"}))
    with pytest.raises(MtError, match="language"):
        backtranslate.read_manifest(tmp_path / "bad.yml")
    (tmp_path / "bad.yml").write_text(yaml.safe_dump({"source": "europarl", "language": "es"}))
    with pytest.raises(MtError, match="files"):
        backtranslate.read_manifest(tmp_path / "bad.yml")


@pytest.mark.parametrize(
    ("parent_version", "child_version", "accepted"),
    [
        (None, None, True),
        (None, "0.1.0", True),
        ("0.1.0", "0.1.0", True),
        ("0.1.0", None, False),
        ("0.1.0", "0.2.0", False),
    ],
)
def test_a_fine_tune_keeps_the_checkpoints_dataset_provenance(
    tmp_path: Path, parent_version, child_version, accepted
):
    install_register(tmp_path)
    parent_dataset = {"name": "parley", "version": parent_version} if parent_version else "none"
    child_dataset = {"name": "parley", "version": child_version} if child_version else "none"
    _, work = run_pipeline(tmp_path, dataset=parent_dataset)
    config = load(
        write_config(
            tmp_path,
            merged(
                CONFIG,
                name="finetune-en-es",
                dataset=child_dataset,
                train={"init_from": "tiny-en-es", "max_steps": 2},
            ),
            "finetune.yml",
        )
    )
    fine = tmp_path / "finetune-en-es"
    shutil.copytree(work / "data", fine / "data", ignore=shutil.ignore_patterns("prepare.json"))
    shutil.copy(work / vocabulary.VOCABULARY_FILE, fine / vocabulary.VOCABULARY_FILE)
    train.encode(config, fine)
    if not accepted:
        with pytest.raises(MtError, match=r"checkpoint used Parley release parley 0\.1\.0"):
            train.run(config, fine, "cpu")
        assert not (fine / "run.json").exists()
        assert not (fine / "best.pt").exists()
        return

    record = train.run(config, fine, "cpu")
    assert record["init_from"] == {
        "run": "tiny-en-es",
        "checkpoint_sha256": sha256_file(work / "best.pt"),
    }
    assert record["steps"] == 2
    text = card.model_card(fine)
    assert "Initialised from" in text and "has not been fine-tuned" not in text
    assert yaml.safe_load(text.split("---\n", 2)[1])["parley-dataset"] == child_dataset
    assert versioning.card_problems(text) == []


@pytest.mark.parametrize("field", ["sources", "dataset", "digest"])
def test_standalone_encoding_refuses_to_relabel_prepared_pairs(tmp_path, capsys, field):
    install_register(tmp_path)
    release = {"name": "parley", "version": "0.1.0"}
    un = "un-parallel-corpus"
    fixture = corpus(tmp_path)
    _, work = run_pipeline(
        tmp_path,
        sources=[un],
        dataset=release,
        recipes={un: fixture["europarl"]},
        train={"max_steps": 1},
    )
    before = {split: sha256_file(work / "data" / f"{split}.pt") for split in data.SPLITS}
    declared = {"sources": [un], "dataset": release}
    error = f"prepared {field}"
    if field == "sources":
        declared["sources"] = ["europarl"]
    elif field == "dataset":
        declared["dataset"] = "none"
    else:
        with (work / "data" / "test.tsv").open("a", encoding="utf-8") as handle:
            handle.write("another pair\totro par\n")
        error = "does not match the digest"
    config = write_config(tmp_path, merged(CONFIG, **declared))

    assert main(["encode", "--config", str(config), "--work-dir", str(work)]) == 1

    assert error in capsys.readouterr().err
    assert read_json(work / "data" / "prepare.json")["dataset"] == release
    assert {split: sha256_file(work / "data" / f"{split}.pt") for split in data.SPLITS} == before
    encoded = train.load_encoded(work / "data" / "train.pt")
    assert encoded["sources"] == [un] and encoded["dataset"] == release


@pytest.mark.parametrize(
    ("split", "field"), [("train", "dataset"), ("dev", "dataset"), ("train", "sources")]
)
def test_standalone_training_checks_provenance_in_each_encoded_split(tmp_path, split, field):
    install_register(tmp_path)
    release = {"name": "parley", "version": "0.1.0"}
    _, parent = run_pipeline(tmp_path, dataset=release, train={"max_steps": 1})
    change = (
        {"dataset": "none"}
        if field == "dataset"
        else {"dataset": release, "sources": ["un-parallel-corpus"]}
    )
    config = load(write_config(tmp_path, merged(CONFIG, name="standalone", **change)))
    work = tmp_path / config.name
    shutil.copytree(parent / "data", work / "data", ignore=shutil.ignore_patterns("prepare.json"))
    shutil.copy(parent / vocabulary.VOCABULARY_FILE, work / vocabulary.VOCABULARY_FILE)
    train.encode(config, work)
    shutil.copy(parent / "data" / f"{split}.pt", work / "data" / f"{split}.pt")

    with pytest.raises(MtError, match=rf"{split}\.pt.*{field}"):
        train.run(config, work, "cpu")
    assert not (work / "run.json").exists() and not (work / "best.pt").exists()


def test_legacy_splits_can_be_reencoded_with_their_declared_provenance(tmp_path):
    install_register(tmp_path)
    config, work = run_pipeline(tmp_path, train={"max_steps": 1})
    path = work / "data" / "train.pt"
    legacy = train.load_encoded(path)
    del legacy["dataset"], legacy["sources"]
    torch.save(legacy, path)

    with pytest.raises(MtError, match="run encode again"):
        train.run(config, work, "cpu")
    train.encode(config, work)
    assert train.run(config, work, "cpu")["sources"] == config.sources


def test_a_fine_tune_attributes_sources_from_its_initial_checkpoint(tmp_path):
    install_register(tmp_path)
    un = "un-parallel-corpus"
    recipes = corpus(tmp_path)
    _, parent = run_pipeline(tmp_path, sources=[un], recipes={un: recipes["europarl"]})
    config = load(
        write_config(tmp_path, merged(CONFIG, name="child", train={"init_from": parent.name}))
    )
    work = tmp_path / config.name
    data.prepare(config, work, recipes)
    shutil.copy(parent / vocabulary.VOCABULARY_FILE, work / vocabulary.VOCABULARY_FILE)
    train.encode(config, work)

    run = train.run(config, work, "cpu")

    assert run["config"]["sources"] == ["europarl"]
    assert sorted(run["sources"]) == ["europarl", un]
    for file in ("last.pt", "best.pt"):
        assert torch.load(work / file, weights_only=True)["sources"] == run["sources"]
    text = card.model_card(work)
    assert yaml.safe_load(text.split("---\n", 2)[1])["parley-sources"] == run["sources"]
    assert card.UN_ACKNOWLEDGEMENT in text and "- UN Parallel Corpus: " in text
    assert versioning.card_problems(text) == []


def test_a_fine_tune_rechecks_inherited_sources_in_the_current_register(tmp_path):
    register_path = install_register(tmp_path)
    un = "un-parallel-corpus"
    recipes = corpus(tmp_path)
    _, parent = run_pipeline(
        tmp_path, sources=[un], recipes={un: recipes["europarl"]}, train={"max_steps": 1}
    )
    config_path = write_config(
        tmp_path, merged(CONFIG, name="child", train={"init_from": parent.name})
    )
    config = load(config_path)
    work = tmp_path / config.name
    data.prepare(config, work, recipes)
    shutil.copy(parent / vocabulary.VOCABULARY_FILE, work / vocabulary.VOCABULARY_FILE)
    train.encode(config, work)
    register = yaml.safe_load(register_path.read_text())
    register["sources"][un].pop("accepted_by")
    register["sources"][un].update(status="rejected", rejected_reason="fixture approval withdrawn")
    register_path.write_text(yaml.safe_dump(register))

    with pytest.raises(MtError, match=r"'un-parallel-corpus' is rejected in sources.yml"):
        train.run(config, work, "cpu")

    assert not (work / "run.json").exists() and not (work / "best.pt").exists()


def test_training_is_refused_when_encoding_leaves_no_training_pairs(tmp_path: Path):
    install_register(tmp_path)
    config = load(write_config(tmp_path, merged(CONFIG, vocab={"max_tokens": 8})))
    work = tmp_path / config.name
    data.prepare(config, work, corpus(tmp_path))
    vocabulary.train(
        work / "data" / "train.tsv",
        config.vocab["size"],
        config.vocab["sample_pairs"],
        work / vocabulary.VOCABULARY_FILE,
    )
    summary = train.encode(config, work)
    assert summary["train"]["pairs"] == 0 and summary["train"]["dropped_truncated"] > 0
    raised: list[MtError] = []

    def attempt():
        try:
            train.run(config, work, "cpu")
        except MtError as error:
            raised.append(error)

    worker = threading.Thread(target=attempt, daemon=True)
    worker.start()
    worker.join(timeout=60)
    assert not worker.is_alive(), "training did not stop on an empty training split"
    assert raised and "no pairs" in str(raised[0])
    assert not (work / "run.json").exists() and not (work / "last.pt").exists()


def test_training_is_refused_when_no_pairs_are_held_out_for_dev(tmp_path: Path):
    install_register(tmp_path)
    config = load(write_config(tmp_path, merged(CONFIG, data={"dev_fraction": 0.0})))
    work = tmp_path / config.name
    data.prepare(config, work, corpus(tmp_path))
    vocabulary.train(
        work / "data" / "train.tsv",
        config.vocab["size"],
        config.vocab["sample_pairs"],
        work / vocabulary.VOCABULARY_FILE,
    )
    summary = train.encode(config, work)
    assert summary["train"]["pairs"] > 0 and summary["dev"]["pairs"] == 0
    with pytest.raises(MtError, match=r"development split .* has no pairs"):
        train.run(config, work, "cpu")
    assert not (work / "run.json").exists()
    assert not (work / "best.pt").exists() and not (work / "last.pt").exists()


def test_a_fine_tune_seeded_from_a_different_vocabulary_is_refused(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path)
    config = load(
        write_config(
            tmp_path,
            merged(CONFIG, name="finetune-en-es", train={"init_from": "tiny-en-es"}),
            "f.yml",
        )
    )
    fine = tmp_path / "finetune-en-es"
    shutil.copytree(work / "data", fine / "data")
    shutil.copy(work / vocabulary.VOCABULARY_FILE, fine / vocabulary.VOCABULARY_FILE)
    (fine / "tokenizer.json").write_text(
        (work / "tokenizer.json").read_text() + " ", encoding="utf-8"
    )
    with pytest.raises(MtError, match="different vocabulary"):
        train.run(config, fine, "cpu")


def test_a_second_preparation_waits_while_the_checked_pairs_are_encoded(tmp_path, monkeypatch):
    install_register(tmp_path)
    config, work = run_pipeline(tmp_path, train={"max_steps": 1})
    un = "un-parallel-corpus"
    recipes = corpus(tmp_path)
    other = load(
        write_config(
            tmp_path,
            merged(CONFIG, sources=[un], dataset={"name": "parley", "version": "0.1.0"}),
            "other.yml",
        )
    )
    second = threading.Thread(target=data.prepare, args=(other, work, {un: recipes["europarl"]}))
    encode_pairs = train.encode_pairs
    waited: list[bool] = []

    def prepare_at_the_handoff(*args, **kwargs):
        if not waited:
            second.start()
            second.join(timeout=0.5)
            waited.append(second.is_alive())
        return encode_pairs(*args, **kwargs)

    monkeypatch.setattr(train, "encode_pairs", prepare_at_the_handoff)
    train.encode(config, work)
    second.join(timeout=30)

    assert waited == [True] and not second.is_alive()
    assert train.load_encoded(work / "data" / "train.pt")["sources"] == ["europarl"]


@pytest.mark.parametrize("parent_file", ["kept", "missing", "replaced"])
def test_a_legacy_fine_tune_is_reused_only_with_its_whole_ancestry(tmp_path, parent_file):
    register_path = install_register(tmp_path)
    un = "un-parallel-corpus"
    recipes = corpus(tmp_path)
    _, first = run_pipeline(
        tmp_path, sources=[un], recipes={un: recipes["europarl"]}, train={"max_steps": 1}
    )

    def fine_tune(name: str, parent: Path) -> tuple[Config, Path]:
        settings = merged(CONFIG, name=name, train={"init_from": parent.name, "max_steps": 1})
        config = load(write_config(tmp_path, settings, f"{name}.yml"))
        work = tmp_path / name
        data.prepare(config, work, recipes)
        shutil.copy(parent / vocabulary.VOCABULARY_FILE, work / vocabulary.VOCABULARY_FILE)
        train.encode(config, work)
        return config, work

    config, legacy = fine_tune("legacy", first)
    train.run(config, legacy, "cpu")
    # As an earlier version wrote it: its own sources only, and no statement about ancestors.
    state = torch.load(legacy / "best.pt", weights_only=True)
    del state["run"][train.ANCESTRY]
    state["sources"] = state["run"]["sources"] = ["europarl"]
    torch.save(state, legacy / "best.pt")
    if parent_file == "missing":
        (first / "best.pt").unlink()
    elif parent_file == "replaced":
        shutil.copy(first / "last.pt", first / "best.pt")
        with (first / "best.pt").open("ab") as handle:
            handle.write(b"changed")

    config, child = fine_tune("child", legacy)
    if parent_file != "kept":
        with pytest.raises(MtError, match="restore it or train again"):
            train.run(config, child, "cpu")
        assert not (child / "best.pt").exists()
        return

    assert sorted(train.run(config, child, "cpu")["sources"]) == ["europarl", un]
    register = yaml.safe_load(register_path.read_text())
    register["sources"][un].pop("accepted_by")
    register["sources"][un].update(status="rejected", rejected_reason="fixture approval withdrawn")
    register_path.write_text(yaml.safe_dump(register))
    with pytest.raises(MtError, match="is rejected in sources.yml"):
        train.run(config, child, "cpu")


def test_a_run_on_operator_supplied_release_pairs_names_no_external_source(tmp_path):
    install_register(tmp_path)
    _, supplied = run_pipeline(tmp_path, train={"max_steps": 1})
    release = {"name": "parley", "version": "0.1.0"}
    config = load(
        write_config(
            tmp_path,
            merged(CONFIG, name="release-only", sources=[], dataset=release),
            "release.yml",
        )
    )
    work = tmp_path / config.name
    shutil.copytree(supplied / "data", work / "data", ignore=shutil.ignore_patterns("prepare.json"))
    with pytest.raises(MtError, match="names no source to fetch"):
        data.prepare(config, work, corpus(tmp_path))
    vocabulary.train(
        work / "data" / "train.tsv",
        config.vocab["size"],
        config.vocab["sample_pairs"],
        work / vocabulary.VOCABULARY_FILE,
    )
    train.encode(config, work)

    assert train.run(config, work, "cpu")["sources"] == []
    text = card.model_card(work)
    front = yaml.safe_load(text.split("---\n", 2)[1])
    assert front["parley-dataset"] == release and front["parley-sources"] == []
    assert "training.mt all" not in text
    assert versioning.card_problems(text) == []
    with pytest.raises(MtError, match="may be empty only when"):
        load(write_config(tmp_path, merged(CONFIG, name="nothing", sources=[]), "nothing.yml"))
