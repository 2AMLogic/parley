"""The whole pipeline end to end on a synthetic corpus, and the rules it enforces."""

import math
import shutil
import threading
from pathlib import Path

import pytest
import torch
import yaml

from tests.training.support import CONFIG, corpus, install_register, merged, write_config
from training.mt import backtranslate, card, data, evaluate, train, vocabulary
from training.mt.common import CHECKPOINT_FORMAT, MtError, read_json, sha256_file
from training.mt.config import Config, load
from training.mt.model import TinyTransformer
from training.mt.translate import Translator

CHECKPOINT_KEYS = {
    "format",
    "version",
    "step",
    "model_args",
    "model",
    "vocabulary_sha256",
    "config",
    "sources",
    "run",
}


def run_pipeline(tmp_path: Path, name: str = "tiny-en-es", **settings) -> tuple[Config, Path]:
    """prepare, vocab, encode and train on the synthetic corpus; the config and run directory."""
    recipes = corpus(tmp_path)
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
    return {
        "vocab_size": model.embed.num_embeddings,
        "d_model": model.d_model,
        "layers": len(model.encoder),
        "heads": layer.self_attention.heads,
        "d_ff": layer.feed_forward.layers[0].out_features,
        "dropout": model.dropout.p,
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
    assert text.startswith("# Model card: tiny-en-es\n")
    assert "Europarl" in text and "**chrF:**" in text and "## Known limits" in text
    assert "| tiny-en-es | en → es |" in card.baseline([work])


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
    assert state["model_args"] == {"vocab_size": size, **settings}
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
    assert architecture_of(model) == arguments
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


def monolingual(tmp_path: Path, source: str = "europarl", language: str = "es") -> Path:
    (tmp_path / "mono.txt").write_text("la casa es muy grande\n\ngracias\n", encoding="utf-8")
    path = tmp_path / "mono.yml"
    path.write_text(yaml.safe_dump({"source": source, "language": language, "files": ["mono.txt"]}))
    return path


def test_backtranslation_records_provenance_and_names_the_source(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path)
    out = tmp_path / "synthetic"
    manifest = monolingual(tmp_path)
    provenance = backtranslate.backtranslate(work / "best.pt", manifest, out, device_name="cpu")
    lines = (out / "pairs.tsv").read_text(encoding="utf-8").splitlines()
    assert len(lines) == provenance["pairs"] == 2
    assert lines[0].endswith("\tla casa es muy grande") and lines[0].split("\t")[0]
    assert provenance["model"]["checkpoint_sha256"] == sha256_file(work / "best.pt")
    assert provenance["model"]["trained_on"] == ["europarl"]
    assert provenance["inputs"] == [
        {"file": "mono.txt", "sha256": sha256_file(tmp_path / "mono.txt"), "lines": 3, "used": 2}
    ]
    assert provenance["synthetic_side"] == "en"
    described = yaml.safe_load((out / "manifest.yml").read_text(encoding="utf-8"))
    assert described["sources"] == ["europarl"] and described["direction"] == "en-es"
    assert read_json(out / "provenance.json") == provenance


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


def test_backtranslation_needs_a_model_that_translates_into_that_language(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path)
    with pytest.raises(MtError, match="target language is en"):
        backtranslate.backtranslate(
            work / "best.pt",
            monolingual(tmp_path, language="en"),
            tmp_path / "no",
            device_name="cpu",
        )


def test_a_manifest_without_its_language_or_files_is_refused(tmp_path: Path):
    install_register(tmp_path)
    (tmp_path / "bad.yml").write_text(yaml.safe_dump({"source": "europarl", "language": "fr"}))
    with pytest.raises(MtError, match="language"):
        backtranslate.read_manifest(tmp_path / "bad.yml")
    (tmp_path / "bad.yml").write_text(yaml.safe_dump({"source": "europarl", "language": "es"}))
    with pytest.raises(MtError, match="files"):
        backtranslate.read_manifest(tmp_path / "bad.yml")


def test_a_trained_run_can_seed_a_fine_tune(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path)
    config = load(
        write_config(
            tmp_path,
            merged(
                CONFIG, name="finetune-en-es", train={"init_from": "tiny-en-es", "max_steps": 2}
            ),
            "finetune.yml",
        )
    )
    fine = tmp_path / "finetune-en-es"
    shutil.copytree(work / "data", fine / "data")
    shutil.copy(work / vocabulary.VOCABULARY_FILE, fine / vocabulary.VOCABULARY_FILE)
    record = train.run(config, fine, "cpu")
    assert record["init_from"] == {
        "run": "tiny-en-es",
        "checkpoint_sha256": sha256_file(work / "best.pt"),
    }
    assert record["steps"] == 2
    text = card.model_card(fine)
    assert "Initialised from" in text and "has not been fine-tuned" not in text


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
