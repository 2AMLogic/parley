"""Post-training weight quantization: integer weights on disk, float32 weights in the model.

Every 2-D weight of a trained checkpoint is stored as signed integers with one symmetric scale
per group of consecutive weights in a row, packed two to a byte below 8 bits. Biases and
normalisation vectors stay float32. ``load_checkpoint`` rebuilds float32 weights from such a
checkpoint, so translating, scoring and back-translating need no code of their own for it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import torch
import torch.nn.functional as F

from training.mt.common import MtError, sha256_file

QUANTIZED_VERSION = 2
METHOD = "round-to-nearest"
DEFAULT_GROUP_SIZE = 128


def largest(bits: int) -> int:
    """The largest integer ``bits`` bits hold: 127 at 8 bits, 7 at 4."""
    return 2 ** (bits - 1) - 1


def _check_bits(bits: int) -> None:
    if bits < 2 or 8 % bits:
        raise MtError(
            f"{bits} bits cannot be stored: only a width that can divide a byte (2, 4 or 8) can"
        )


def pack(values: torch.Tensor, bits: int) -> torch.Tensor:
    """Signed ``bits``-bit integers [rows, n] as uint8 [rows, ceil(n * bits / 8)].

    Each byte holds ``8 // bits`` values in two's complement, the first in its low bits; the
    bits after an odd count are zero.
    """
    _check_bits(bits)
    per_byte = 8 // bits
    count = values.shape[1]
    values = F.pad(values, (0, -(-count // per_byte) * per_byte - count))
    shifts = torch.arange(per_byte, dtype=torch.int32) * bits
    nibbles = values.to(torch.int32).view(values.shape[0], -1, per_byte) & ((1 << bits) - 1)
    return (nibbles << shifts).sum(dim=-1).to(torch.uint8)


def unpack(packed: torch.Tensor, bits: int, count: int) -> torch.Tensor:
    """The first ``count`` signed integers of each row of ``packed``, as int8."""
    per_byte = 8 // bits
    shifts = torch.arange(per_byte, dtype=torch.int16) * bits
    values = (packed.to(torch.int16).unsqueeze(-1) >> shifts) & ((1 << bits) - 1)
    values = values.view(packed.shape[0], -1)[:, :count]
    return torch.where(values < 1 << (bits - 1), values, values - (1 << bits)).to(torch.int8)


def quantize(weight: torch.Tensor, bits: int, group_size: int | None = None) -> dict[str, Any]:
    """Symmetric round-to-nearest of a 2-D ``weight``.

    A group is ``group_size`` consecutive weights of one row, or the whole row when ``None``;
    the last group of a row may be shorter. Each group gets ``scale = max|w| / largest(bits)``
    and ``round(w / scale)`` clamped to the signed range. An all-zero group has scale 0 and
    gives zeros back.
    """
    _check_bits(bits)
    rows, columns = weight.shape
    group = columns if group_size is None else group_size
    if group < 1:
        raise MtError(f"the group size must be a positive number of weights, not {group_size}")
    padded = -(-columns // group) * group
    grouped = F.pad(weight.float(), (0, padded - columns)).view(rows, -1, group)
    scale = grouped.abs().amax(dim=-1, keepdim=True) / largest(bits)
    divisor = torch.where(scale > 0, scale, torch.ones_like(scale))
    integers = torch.round(grouped / divisor).clamp(-largest(bits), largest(bits))
    integers = integers.view(rows, -1)[:, :columns].to(torch.int32)
    return {
        "shape": [rows, columns],
        "bits": bits,
        "group_size": group,
        "values": (integers.to(torch.int8) if bits == 8 else pack(integers, bits)).contiguous(),
        "scales": scale[:, :, 0].contiguous(),
    }


def integers(entry: dict[str, Any]) -> torch.Tensor:
    """The signed integers a quantized entry stores, unpacked and padded to whole groups:
    [rows, groups * group size]."""
    rows, columns = entry["shape"]
    group = entry["group_size"]
    if entry["bits"] == 8:
        values = entry["values"]
    else:
        values = unpack(entry["values"], entry["bits"], columns)
    return F.pad(values, (0, -(-columns // group) * group - columns))


def dequantize(entry: dict[str, Any]) -> torch.Tensor:
    """The float32 weights a quantized entry stands for: each integer times its group's scale."""
    rows, columns = entry["shape"]
    grouped = integers(entry).float().view(rows, -1, entry["group_size"])
    return (grouped * entry["scales"].unsqueeze(-1)).view(rows, -1)[:, :columns]


def rebuild(weights: dict[str, Any]) -> dict[str, torch.Tensor]:
    """The float32 state dict a checkpoint's ``model`` section stands for, packed or not."""
    return {
        name: entry if isinstance(entry, torch.Tensor) else dequantize(entry)
        for name, entry in weights.items()
    }


def label(bits: int, group_size: int | None) -> str:
    """The name of a precision: ``int8`` with one scale per row, or ``int4-g128``."""
    return f"int{bits}" if group_size is None else f"int{bits}-g{group_size}"


def quantize_checkpoint(
    checkpoint: Path, bits: int, *, group_size: int | None = None
) -> dict[str, Any]:
    """Write the ``bits``-bit variant of ``checkpoint`` beside it and say what was written.

    ``group_size`` weights share a scale below 8 bits; ``None`` is one scale per row, which is
    what 8 bits uses. The weights are read from the loaded model, so the embedding and output
    matrices, one tensor there, are stored once even where the source stored them twice.
    """
    from training.mt.train import load_checkpoint

    _check_bits(bits)
    model, state = load_checkpoint(checkpoint)
    if "quantization" in state:
        raise MtError(f"{checkpoint} is already quantized: quantize a float32 checkpoint instead")
    if state["model_args"].get("ternary"):
        raise MtError(
            f"{checkpoint} was trained with ternary weights: pack them with `export-ternary`"
        )
    weights: dict[str, Any] = {}
    entries: dict[int, dict[str, Any]] = {}
    quantized = []
    for name, tensor in model.state_dict().items():
        if tensor.dim() != 2:
            weights[name] = tensor
            continue
        key = tensor.data_ptr()
        if key not in entries:
            entries[key] = quantize(tensor, bits, group_size)
        weights[name] = entries[key]
        quantized.append(name)
    state.update(
        {
            "version": QUANTIZED_VERSION,
            "model": weights,
            "quantization": {
                "method": METHOD,
                "bits": bits,
                "group_size": group_size,
                "from_checkpoint": {"file": checkpoint.name, "sha256": sha256_file(checkpoint)},
                "tensors": sorted(quantized),
            },
        }
    )
    path = checkpoint.with_name(f"{checkpoint.stem}.{label(bits, group_size)}.pt")
    torch.save(state, path)
    return {
        "file": path.name,
        "sha256": sha256_file(path),
        "bytes": path.stat().st_size,
        "quantization": state["quantization"],
    }
