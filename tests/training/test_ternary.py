"""Ternary weights: the layer, its gradients, the configs and the packed export."""

import shutil
from pathlib import Path

import pytest
import torch
import torch.nn.functional as F
from torch import nn

from tests.training.support import (
    CHECKPOINT_KEYS,
    CONFIG,
    REPO,
    install_register,
    merged,
    write_config,
)
from tests.training.test_pipeline import run_pipeline
from training.mt import card, evaluate, quantize, ternary, train, vocabulary
from training.mt.__main__ import main
from training.mt.common import PAD, MtError, read_json, sha256_file
from training.mt.config import Config, load
from training.mt.model import TinyTransformer
from training.mt.ternary import TernaryLinear

ARGUMENTS = {
    "vocab_size": 40,
    "d_model": 16,
    "layers": 2,
    "heads": 2,
    "d_ff": 32,
    "dropout": 0.0,
}
CONFIGS = REPO / "training" / "mt" / "configs"
TERNARY_SETTINGS = ("ternary", "ternary_group_size")
# Per encoder layer: query, key, value and output, then two feed-forward matrices. A decoder layer
# has a second attention.
MATRICES_PER_LAYER_PAIR = 6 + 10


def tiny(group_size: int | None = None) -> TinyTransformer:
    torch.manual_seed(0)
    return TinyTransformer(**ARGUMENTS, ternary=True, ternary_group_size=group_size)


def batch() -> tuple[torch.Tensor, torch.Tensor]:
    source = torch.tensor([[5, 6, 7, 3, PAD], [8, 9, 3, PAD, PAD]])
    target = torch.tensor([[2, 10, 11, 3], [2, 12, 3, PAD]])
    return source, target


def loss_of(model: TinyTransformer) -> torch.Tensor:
    source, target = batch()
    logits = model(source, target[:, :-1])
    return F.cross_entropy(
        logits.reshape(-1, logits.shape[-1]), target[:, 1:].reshape(-1), ignore_index=PAD
    )


def ternary_layers(model: nn.Module) -> list[TernaryLinear]:
    return [module for module in model.modules() if isinstance(module, TernaryLinear)]


def ternary_checkpoint(path: Path, group_size: int | None = None) -> TinyTransformer:
    """Save a tiny ternary model to ``path``, a few optimiser steps away from its initial weights,
    and return it."""
    model = tiny(group_size)
    optimizer = torch.optim.Adam(model.parameters(), lr=0.01)
    for _ in range(3):
        optimizer.zero_grad()
        loss_of(model).backward()
        optimizer.step()
    model.eval()
    config = Config.from_dict(
        merged(CONFIG, model={"ternary": True, "ternary_group_size": group_size})
    )
    arguments = {**ARGUMENTS, "ternary": True, "ternary_group_size": group_size}
    train.save_checkpoint(
        path, model.state_dict(), config, {"vocabulary_sha256": "0" * 64}, 7, arguments
    )
    return model


def test_each_weight_becomes_minus_one_zero_or_one_times_the_absmean_of_its_matrix():
    weight = torch.tensor([[0.1, -0.5, 2.0, 0.0], [0.4, -0.3, -1.9, 0.2]])
    values, scales = ternary.ternarize(weight)
    assert scales.shape == (1, 1) and torch.allclose(scales[0, 0], weight.abs().mean())
    assert values.tolist() == [[0, -1, 1, 0], [1, 0, -1, 0]]
    torch.manual_seed(0)
    weight = torch.randn(6, 8)
    values, scales = ternary.ternarize(weight)
    assert set(values.unique().tolist()) <= {-1.0, 0.0, 1.0}
    assert torch.equal(values, torch.round(weight / weight.abs().mean()).clamp(-1, 1))


def test_with_groups_each_group_of_a_row_has_its_own_absmean_scale():
    weight = torch.tensor([[0.1, -0.5, 2.0, 0.0], [1.0, 1.0, -0.2, 0.2]])
    values, scales = ternary.ternarize(weight, 2)
    assert torch.allclose(scales, torch.tensor([[0.3, 1.0], [1.0, 0.2]]))
    assert values.tolist() == [[0, -1, 1, 0], [1, 1, -1, 1]]
    assert torch.allclose(
        ternary.ternary_weight(weight, 2),
        torch.tensor([[0.0, -0.3, 1.0, 0.0], [1.0, 1.0, -0.2, 0.2]]),
    )


def test_an_all_zero_matrix_stays_zero():
    values, scales = ternary.ternarize(torch.zeros(3, 4))
    assert values.abs().max() == 0 and scales[0, 0] == ternary.EPSILON
    assert ternary.ternary_weight(torch.zeros(3, 4), 2).abs().max() == 0


def test_a_group_must_divide_a_row():
    with pytest.raises(ValueError, match="does not divide"):
        TernaryLinear(10, 4, group_size=4)
    with pytest.raises(ValueError, match="does not divide"):
        ternary.ternarize(torch.randn(2, 10), 4)
    with pytest.raises(ValueError, match="needs ternary"):
        TinyTransformer(**ARGUMENTS, ternary_group_size=8)


@pytest.mark.parametrize("group", [None, 4])
def test_the_layer_computes_with_the_ternary_values_times_their_scales(group: int | None):
    torch.manual_seed(0)
    layer = TernaryLinear(8, 3, group_size=group)
    values, scales = layer.ternary()
    assert values.dtype == torch.int8 and set(values.unique().tolist()) <= {-1, 0, 1}
    assert scales.shape == (3, 1 if group is None else 2) and scales.dtype == torch.float32
    size = 8 if group is None else group
    weight = (values.float().view(3, -1, size) * scales.unsqueeze(-1)).view(3, 8)
    x = torch.randn(5, 8)
    assert torch.equal(layer(x), F.linear(x, weight, layer.bias))


def test_the_latent_weight_gets_the_gradient_of_the_weight_the_layer_used():
    torch.manual_seed(0)
    layer = TernaryLinear(8, 3)
    x = torch.randn(5, 8)
    layer(x).pow(2).sum().backward()
    values, scales = layer.ternary()
    used = (values.float() * scales).requires_grad_()
    bias = layer.bias.detach().clone().requires_grad_()
    F.linear(x, used, bias).pow(2).sum().backward()
    assert layer.weight.grad is not None and layer.weight.grad.abs().sum() > 0
    assert torch.allclose(layer.weight.grad, used.grad)
    assert torch.allclose(layer.bias.grad, bias.grad)


def test_every_attention_and_feed_forward_matrix_is_ternary_and_the_rest_full_precision():
    model = tiny()
    layers = ternary_layers(model)
    assert len(layers) == ARGUMENTS["layers"] * MATRICES_PER_LAYER_PAIR
    assert type(model.head) is nn.Linear and model.head.weight is model.embed.weight
    names = ternary.layout(model)
    assert len(names["ternary"]) == len(layers)
    assert all("attention" in name or "feed_forward" in name for name in names["ternary"])
    kept = set(names["full_precision"])
    assert {"embed.weight", "head.weight", "position.weight", "norm.weight"} <= kept
    assert all(
        name.endswith(".bias")
        or "norm" in name
        or "embed" in name
        or name in ("head.weight", "position.weight")
        for name in kept
    )
    assert kept | set(names["ternary"]) == set(model.state_dict())
    assert not ternary_layers(TinyTransformer(**ARGUMENTS))


@pytest.mark.parametrize("group", [None, 8])
def test_the_gradient_reaches_every_latent_weight_of_a_ternary_model(group: int | None):
    model = tiny(group)
    loss_of(model).backward()
    for layer in ternary_layers(model):
        assert layer.weight.grad is not None and layer.weight.grad.abs().sum() > 0


def test_training_a_ternary_model_moves_the_loss_down():
    model = tiny()
    optimizer = torch.optim.Adam(model.parameters(), lr=0.01)
    losses = []
    for _ in range(40):
        optimizer.zero_grad()
        loss = loss_of(model)
        loss.backward()
        optimizer.step()
        losses.append(float(loss.detach()))
    assert losses[-1] < losses[0]


@pytest.mark.parametrize("group", [None, 8])
def test_a_forward_and_backward_pass_runs_under_bf16_autocast_on_the_cpu(group: int | None):
    """CUDA runs train under bf16 autocast, a path CPU runs do not otherwise take (#74)."""
    model = tiny(group).train()
    with torch.autocast("cpu", dtype=torch.bfloat16):
        source, target = batch()
        logits = model(source, target[:, :-1])
        loss = F.cross_entropy(
            logits.reshape(-1, logits.shape[-1]), target[:, 1:].reshape(-1), ignore_index=PAD
        )
    assert logits.dtype == torch.bfloat16 and torch.isfinite(loss)
    loss.backward()
    for layer in ternary_layers(model):
        grad = layer.weight.grad
        assert grad is not None and grad.dtype == torch.float32
        assert torch.isfinite(grad).all() and grad.abs().sum() > 0


@pytest.mark.parametrize(("group", "name"), [(None, "best.ternary.pt"), (8, "best.ternary-g8.pt")])
def test_the_packed_export_gives_the_logits_of_the_trained_model(
    tmp_path: Path, group: int | None, name: str
):
    trained = ternary_checkpoint(tmp_path / "best.pt", group)
    written = ternary.export(tmp_path / "best.pt")
    assert written["file"] == name
    packed, state = train.load_checkpoint(tmp_path / name)
    assert not ternary_layers(packed) and packed.head.weight is packed.embed.weight
    latent, _ = train.load_checkpoint(tmp_path / "best.pt")
    source, target = batch()
    with torch.no_grad():
        expected = trained(source, target)
        assert torch.allclose(packed(source, target), expected, rtol=0, atol=1e-6)
        assert torch.allclose(latent(source, target), expected, rtol=0, atol=1e-6)
        assert torch.equal(packed.generate(source, 6), trained.generate(source, 6))
    weights = torch.load(tmp_path / "best.pt", weights_only=True)["model"]
    for tensor_name in state["quantization"]["tensors"]:
        entry, weight = state["model"][tensor_name], weights[tensor_name]
        rows, columns = weight.shape
        size = columns if group is None else group
        assert entry["shape"] == [rows, columns]
        assert entry["bits"] == 2 and entry["group_size"] == size
        assert entry["values"].dtype == torch.uint8
        assert entry["values"].shape == (rows, -(-columns // 4))
        assert set(quantize.integers(entry).unique().tolist()) <= {-1, 0, 1}
        scales = weight.abs().view(rows, -1, size).mean(dim=-1)
        if group is None:
            scales = weight.abs().mean().expand(rows, 1)
        assert torch.allclose(entry["scales"], scales)


def test_the_export_records_its_layout_and_its_size(tmp_path: Path):
    trained = ternary_checkpoint(tmp_path / "best.pt")
    written = ternary.export(tmp_path / "best.pt")
    state = torch.load(tmp_path / written["file"], weights_only=True)
    source = torch.load(tmp_path / "best.pt", weights_only=True)
    assert set(state) == CHECKPOINT_KEYS | {"quantization"} and state["version"] == 2
    for key in ("step", "config", "sources", "vocabulary_sha256", "run"):
        assert state[key] == source[key]
    assert state["model_args"] == {
        **source["model_args"],
        "ternary": False,
        "ternary_group_size": None,
    }
    layout = ternary.layout(trained)
    record = state["quantization"]
    assert {key: record[key] for key in record if key != "bytes"} == {
        "method": "trained-ternary",
        "bits": 2,
        "group_size": None,
        "scales": "one absmean scale per matrix",
        "from_checkpoint": {"file": "best.pt", "sha256": sha256_file(tmp_path / "best.pt")},
        "tensors": layout["ternary"],
        "full_precision": layout["full_precision"],
    }
    assert len(record["tensors"]) == ARGUMENTS["layers"] * MATRICES_PER_LAYER_PAIR
    for name in record["full_precision"]:
        kept = state["model"][name]
        assert kept.dtype == torch.float32 and torch.equal(kept, source["model"][name])
    model = state["model"]
    assert model["embed.weight"].data_ptr() == model["head.weight"].data_ptr()
    packed = [state["model"][name] for name in record["tensors"]]
    assert record["bytes"]["ternary"] == sum(
        entry["values"].numel() + 4 * entry["scales"].numel() for entry in packed
    )
    kept_once = {
        state["model"][name].data_ptr(): state["model"][name] for name in layout["full_precision"]
    }
    assert record["bytes"]["full_precision"] == sum(4 * t.numel() for t in kept_once.values())
    assert written["quantization"] == record
    assert written["sha256"] == sha256_file(tmp_path / written["file"])
    assert written["bytes"] == (tmp_path / written["file"]).stat().st_size
    assert written["bytes"] < (tmp_path / "best.pt").stat().st_size


def test_the_command_writes_the_export_and_reports_its_size(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    ternary_checkpoint(tmp_path / "best.pt", 8)
    assert main(["export-ternary", "--checkpoint", str(tmp_path / "best.pt")]) == 0
    written = tmp_path / "best.ternary-g8.pt"
    sizes = torch.load(written, weights_only=True)["quantization"]["bytes"]
    out = capsys.readouterr().out
    assert out.startswith(f"best.ternary-g8.pt: {written.stat().st_size:,} bytes")
    assert f"{sizes['ternary']:,}" in out and f"{sizes['full_precision']:,}" in out
    assert sha256_file(written) in out


def test_the_export_refuses_what_a_ternary_run_did_not_write(tmp_path: Path):
    torch.manual_seed(0)
    train.save_checkpoint(
        tmp_path / "float.pt",
        TinyTransformer(**ARGUMENTS).state_dict(),
        Config.from_dict(CONFIG),
        {"vocabulary_sha256": "0" * 64},
        7,
        ARGUMENTS,
    )
    with pytest.raises(MtError, match="not trained with ternary weights"):
        ternary.export(tmp_path / "float.pt")
    ternary_checkpoint(tmp_path / "best.pt")
    ternary.export(tmp_path / "best.pt")
    with pytest.raises(MtError, match="already packed"):
        ternary.export(tmp_path / "best.ternary.pt")
    with pytest.raises(MtError, match="ternary weights"):
        quantize.quantize_checkpoint(tmp_path / "best.pt", 8)
    assert not (tmp_path / "best.int8.pt").exists()


@pytest.mark.parametrize("direction", ["en-es", "es-en"])
def test_each_ternary_config_is_its_baseline_with_ternary_weights(direction: str):
    """The gap to the baseline compares like with like: same sources, data, vocabulary, test set
    and architecture, only the weights differ."""
    baseline = load(CONFIGS / f"baseline-{direction}.yml", root=REPO)
    ternary_config = load(CONFIGS / f"ternary-{direction}.yml", root=REPO)
    assert ternary_config.raw["direction"] == baseline.raw["direction"]
    for section in ("sources", "data", "vocab", "eval"):
        assert ternary_config.raw[section] == baseline.raw[section], section

    def architecture(config: Config) -> dict:
        return {key: value for key, value in config.model.items() if key not in TERNARY_SETTINGS}

    assert architecture(ternary_config) == architecture(baseline)
    assert baseline.model["ternary"] is False
    assert ternary_config.model["ternary"] is True
    assert ternary_config.model["ternary_group_size"] is None
    assert ternary_config.train["init_from"] is None


def test_a_ternary_run_records_its_weights_and_its_export_scores_as_it_does(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path, "ternary-en-es", model={"ternary": True})
    run = read_json(work / "run.json")
    model, _ = train.load_checkpoint(work / "best.pt")
    layout = ternary.layout(model)
    assert run["ternary"] == {
        "route": "from scratch",
        "init_from": None,
        "scales": "one absmean scale per matrix",
        "group_size": None,
        "ternary_tensors": layout["ternary"],
        "full_precision_tensors": layout["full_precision"],
    }
    latent = evaluate.evaluate(work / "best.pt", work_dir=work, with_latency=False)
    written = ternary.export(work / "best.pt")
    record = evaluate.evaluate(work / written["file"], work_dir=work, with_latency=False)
    assert record["quantization"] == written["quantization"]
    assert record["checkpoint"]["bytes"] == written["bytes"]
    assert record["test_set"] == latent["test_set"]
    assert record["scores"] == latent["scores"]
    assert record["gap"] == {"bleu": 0.0, "chrf": 0.0}
    assert (work / "best.ternary.hypotheses.txt").read_text(encoding="utf-8") == (
        work / "best.hypotheses.txt"
    ).read_text(encoding="utf-8")
    scores = record["scores"]
    assert card.results([work]).splitlines()[3] == (
        f"| ternary-en-es | en → es | ternary | best.ternary.pt | {written['bytes']:,} | "
        f"{scores['chrf']} | {scores['bleu']} | +0.00 | +0.00 | — |"
    )
    text = card.model_card(work)
    assert "- **Weights:** ternary (-1, 0 or +1 times a scale) in the 16 attention and " in text
    assert "one absmean scale per matrix, trained from scratch;" in text


def test_quantization_aware_training_starts_from_a_float32_run(tmp_path: Path):
    install_register(tmp_path)
    _, work = run_pipeline(tmp_path)
    config = load(
        write_config(
            tmp_path,
            merged(
                CONFIG,
                name="ternary-qat-en-es",
                model={"ternary": True, "ternary_group_size": 8},
                train={"init_from": "tiny-en-es", "max_steps": 2},
            ),
            "qat.yml",
        )
    )
    qat = tmp_path / "ternary-qat-en-es"
    shutil.copytree(work / "data", qat / "data")
    shutil.copy(work / vocabulary.VOCABULARY_FILE, qat / vocabulary.VOCABULARY_FILE)
    record = train.run(config, qat, "cpu")
    started = {"run": "tiny-en-es", "checkpoint_sha256": sha256_file(work / "best.pt")}
    assert record["ternary"]["route"] == "quantization-aware training"
    assert record["ternary"]["init_from"] == started == record["init_from"]
    assert record["ternary"]["group_size"] == 8
    assert record["ternary"]["scales"] == (
        "one absmean scale per group of 8 consecutive weights in a row"
    )
    text = card.model_card(qat)
    assert "learned by quantization-aware training from run `tiny-en-es`" in text
    assert "best.ternary-g8.pt" == ternary.export(qat / "best.pt")["file"]
