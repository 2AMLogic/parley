"""The quantizer, the packed integers and the quantized checkpoint format, on a tiny model."""

from pathlib import Path

import pytest
import torch
import torch.nn.functional as F

from tests.training.support import CHECKPOINT_KEYS, CONFIG
from training.mt import quantize, train
from training.mt.__main__ import main
from training.mt.common import CHECKPOINT_FORMAT, MtError, sha256_file
from training.mt.config import Config
from training.mt.model import TinyTransformer

ARGUMENTS = {
    "vocab_size": 40,
    "d_model": 16,
    "layers": 1,
    "heads": 2,
    "d_ff": 32,
    "dropout": 0.0,
}
KEPT_FLOAT32 = "encoder.0.norm1.weight"


def checkpoint_at(path: Path, *, tied: bool = True) -> None:
    """Save a tiny model to ``path``.

    ``tied`` false writes the embedding/output matrix twice, the way checkpoints were saved
    before the tie was kept.
    """
    torch.manual_seed(0)
    model = TinyTransformer(**ARGUMENTS)
    weights = model.state_dict()
    if not tied:
        weights["head.weight"] = weights["head.weight"].clone()
    train.save_checkpoint(
        path, weights, Config.from_dict(CONFIG), {"vocabulary_sha256": "0" * 64}, 7, ARGUMENTS
    )


def padded(weight: torch.Tensor, group: int) -> torch.Tensor:
    """``weight`` [rows, columns] zero-padded to whole groups and seen as [rows, groups, group]."""
    columns = weight.shape[1]
    return F.pad(weight, (0, -(-columns // group) * group - columns)).view(
        weight.shape[0], -1, group
    )


def group_size(group: int | None, columns: int) -> int:
    return columns if group is None else group


@pytest.mark.parametrize(("bits", "group"), [(8, None), (4, 5), (4, 16)])
def test_weights_come_back_within_half_a_scale_step(tmp_path: Path, bits: int, group: int | None):
    checkpoint_at(tmp_path / "best.pt")
    written = quantize.quantize_checkpoint(tmp_path / "best.pt", bits, group_size=group)
    original, _ = train.load_checkpoint(tmp_path / "best.pt")
    rebuilt, _ = train.load_checkpoint(tmp_path / written["file"])
    largest = 2 ** (bits - 1) - 1
    for name, weight in original.state_dict().items():
        back = rebuilt.state_dict()[name]
        if weight.dim() != 2:
            assert torch.equal(back, weight)
            continue
        size = group_size(group, weight.shape[1])
        scale = padded(weight, size).abs().amax(dim=-1) / largest
        error = (padded(back, size) - padded(weight, size)).abs()
        assert (error <= scale[..., None] / 2 + 1e-6).all(), name


def test_eight_bit_stores_signed_integers_with_one_scale_per_row(tmp_path: Path):
    checkpoint_at(tmp_path / "best.pt")
    quantize.quantize_checkpoint(tmp_path / "best.pt", 8)
    model, state = train.load_checkpoint(tmp_path / "best.int8.pt")
    for name, weight in model.state_dict().items():
        entry = state["model"][name]
        if weight.dim() != 2:
            assert isinstance(entry, torch.Tensor) and entry.dtype == torch.float32
            continue
        rows, columns = weight.shape
        assert entry["bits"] == 8 and entry["group_size"] == columns
        assert entry["values"].dtype == torch.int8 and entry["values"].shape == weight.shape
        assert entry["values"].abs().max() <= 127
        assert entry["scales"].shape == (rows, 1)
        assert torch.allclose(entry["scales"][:, 0], weight.abs().amax(dim=1) / 127)


def test_four_bit_stores_packed_integers_with_one_scale_per_group(tmp_path: Path):
    checkpoint_at(tmp_path / "best.pt")
    quantize.quantize_checkpoint(tmp_path / "best.pt", 4, group_size=7)
    model, state = train.load_checkpoint(tmp_path / "best.int4-g7.pt")
    for name, weight in model.state_dict().items():
        entry = state["model"][name]
        if weight.dim() != 2:
            continue
        rows, columns = weight.shape
        groups = -(-columns // 7)
        assert entry["bits"] == 4 and entry["group_size"] == 7
        assert entry["values"].dtype == torch.uint8
        assert entry["values"].shape == (rows, -(-columns // 2))
        assert quantize.integers(entry).shape == (rows, groups * 7)
        assert quantize.integers(entry).abs().max() <= 7
        assert entry["scales"].shape == (rows, groups)
        assert torch.allclose(entry["scales"], padded(weight, 7).abs().amax(dim=-1) / 7)


@pytest.mark.parametrize(
    ("columns", "group", "groups"),
    [(16, 4, 4), (16, 5, 4), (16, 32, 1)],
)
def test_groups_stay_within_a_row_and_the_last_one_may_be_short(
    columns: int, group: int, groups: int
):
    """A group size that divides the row, one that does not, and one longer than the row."""
    torch.manual_seed(1)
    weight = torch.randn(3, columns)
    entry = quantize.quantize(weight, 4, group)
    assert entry["shape"] == [3, columns] and entry["scales"].shape == (3, groups)
    back = quantize.dequantize(entry)
    assert back.shape == weight.shape and torch.isfinite(back).all()
    scale = padded(weight, group).abs().amax(dim=-1) / 7
    error = (padded(back, group) - padded(weight, group)).abs()
    assert (error <= scale[..., None] / 2 + 1e-6).all()


def test_an_all_zero_group_gives_zeros_back():
    weight = torch.randn(3, 8)
    weight[1] = 0
    weight[2, 4:] = 0
    entry = quantize.quantize(weight, 4, 4)
    assert entry["scales"][1].tolist() == [0.0, 0.0] and entry["scales"][2, 1] == 0
    assert quantize.integers(entry)[1].abs().max() == 0
    assert quantize.integers(entry)[2, 4:].abs().max() == 0
    back = quantize.dequantize(entry)
    assert back[1].abs().max() == 0 and back[2, 4:].abs().max() == 0


def test_the_zero_pad_row_of_a_fresh_model_is_all_zero_after_quantization(tmp_path: Path):
    checkpoint_at(tmp_path / "best.pt")
    quantize.quantize_checkpoint(tmp_path / "best.pt", 4, group_size=5)
    state = torch.load(tmp_path / "best.int4-g5.pt", weights_only=True)
    entry = state["model"]["embed.weight"]
    assert quantize.integers(entry)[0].abs().max() == 0 and entry["scales"][0].abs().max() == 0


def test_four_bit_values_are_packed_two_to_a_byte_and_come_back_exactly():
    values = torch.tensor([[-7, -1, 0, 1, 7, -7], [3, -2, 5, -5, 6, -6]])
    packed = quantize.pack(values, 4)
    assert packed.dtype == torch.uint8 and packed.shape == (2, 3)
    assert packed[0].tolist() == [0xF9, 0x10, 0x97]
    assert torch.equal(quantize.unpack(packed, 4, 6), values)
    every = torch.arange(-7, 8).view(1, -1)
    assert torch.equal(quantize.unpack(quantize.pack(every, 4), 4, 15), every)


def test_an_odd_count_leaves_the_last_high_nibble_zero():
    packed = quantize.pack(torch.tensor([[1, 2, 3]]), 4)
    assert packed.tolist() == [[0x21, 0x03]]
    assert torch.equal(quantize.unpack(packed, 4, 3), torch.tensor([[1, 2, 3]]))


@pytest.mark.parametrize("bits", [1, 3, 16])
def test_only_widths_that_divide_a_byte_can_be_quantized(bits: int):
    with pytest.raises(MtError, match="divide a byte"):
        quantize.quantize(torch.randn(2, 8), bits, 4)


def test_a_group_size_must_be_positive():
    with pytest.raises(MtError, match="group size"):
        quantize.quantize(torch.randn(2, 8), 4, 0)


@pytest.mark.parametrize("tied", [True, False])
def test_the_tied_matrix_is_stored_once_and_is_one_tensor_after_loading(tmp_path: Path, tied: bool):
    checkpoint_at(tmp_path / "best.pt", tied=tied)
    quantize.quantize_checkpoint(tmp_path / "best.pt", 8)
    state = torch.load(tmp_path / "best.int8.pt", weights_only=True)
    assert state["model"]["embed.weight"] is state["model"]["head.weight"]
    assert {"embed.weight", "head.weight"} <= set(state["quantization"]["tensors"])
    model, _ = train.load_checkpoint(tmp_path / "best.int8.pt")
    assert model.head.weight is model.embed.weight


def test_a_quantized_checkpoint_is_smaller_than_its_source(tmp_path: Path):
    checkpoint_at(tmp_path / "best.pt")
    int8 = quantize.quantize_checkpoint(tmp_path / "best.pt", 8)
    int4 = quantize.quantize_checkpoint(tmp_path / "best.pt", 4, group_size=128)
    assert int4["bytes"] < int8["bytes"] < (tmp_path / "best.pt").stat().st_size


def test_quantizing_the_same_checkpoint_twice_gives_the_same_weights(tmp_path: Path):
    checkpoint_at(tmp_path / "best.pt")
    quantize.quantize_checkpoint(tmp_path / "best.pt", 4, group_size=8)
    first, _ = train.load_checkpoint(tmp_path / "best.int4-g8.pt")
    quantize.quantize_checkpoint(tmp_path / "best.pt", 4, group_size=8)
    second, _ = train.load_checkpoint(tmp_path / "best.int4-g8.pt")
    for name, tensor in first.state_dict().items():
        assert torch.equal(tensor, second.state_dict()[name]), name


def test_the_checkpoint_carries_its_provenance_and_keeps_its_sources(tmp_path: Path):
    checkpoint_at(tmp_path / "best.pt")
    source = torch.load(tmp_path / "best.pt", weights_only=True)
    int4 = quantize.quantize_checkpoint(tmp_path / "best.pt", 4, group_size=128)
    int8 = quantize.quantize_checkpoint(tmp_path / "best.pt", 8)
    for written, bits, group in ((int4, 4, 128), (int8, 8, None)):
        state = torch.load(tmp_path / written["file"], weights_only=True)
        assert set(state) == CHECKPOINT_KEYS | {"quantization"}
        assert state["format"] == CHECKPOINT_FORMAT and state["version"] == 2
        for key in ("step", "model_args", "config", "sources", "vocabulary_sha256", "run"):
            assert state[key] == source[key]
        assert state["quantization"] == {
            "method": "round-to-nearest",
            "bits": bits,
            "group_size": group,
            "from_checkpoint": {"file": "best.pt", "sha256": sha256_file(tmp_path / "best.pt")},
            "tensors": sorted(
                name for name, tensor in source["model"].items() if tensor.dim() == 2
            ),
        }
        assert written["quantization"] == state["quantization"]
        assert written["sha256"] == sha256_file(tmp_path / written["file"])
        assert written["bytes"] == (tmp_path / written["file"]).stat().st_size
    assert int8["file"] == "best.int8.pt" and int4["file"] == "best.int4-g128.pt"
    kept = torch.load(tmp_path / "best.int8.pt", weights_only=True)["model"][KEPT_FLOAT32]
    assert isinstance(kept, torch.Tensor) and kept.dtype == torch.float32


def test_quantize_refuses_a_checkpoint_this_pipeline_did_not_train(tmp_path: Path):
    torch.save({"model": {}}, tmp_path / "foreign.pt")
    with pytest.raises(MtError, match="rule 3"):
        quantize.quantize_checkpoint(tmp_path / "foreign.pt", 8)


def test_quantize_refuses_a_checkpoint_that_is_already_quantized(tmp_path: Path):
    checkpoint_at(tmp_path / "best.pt")
    quantize.quantize_checkpoint(tmp_path / "best.pt", 8)
    with pytest.raises(MtError, match="already quantized"):
        quantize.quantize_checkpoint(tmp_path / "best.int8.pt", 4, group_size=128)
    assert not (tmp_path / "best.int8.int4-g128.pt").exists()


@pytest.mark.parametrize(
    ("arguments", "name"),
    [
        (["--bits", "8"], "best.int8.pt"),
        (["--bits", "4"], "best.int4-g128.pt"),
        (["--bits", "4", "--group-size", "7"], "best.int4-g7.pt"),
    ],
)
def test_the_command_writes_the_variant_beside_its_source_and_reports_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], name: str
):
    checkpoint_at(tmp_path / "best.pt")
    assert main(["quantize", "--checkpoint", str(tmp_path / "best.pt"), *arguments]) == 0
    written = tmp_path / name
    assert written.is_file()
    out = capsys.readouterr().out
    assert name in out and f"{written.stat().st_size:,}" in out
    assert sha256_file(written) in out
