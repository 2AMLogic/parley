"""Ternary weights learned in training: each weight is -1, 0 or +1 times a shared scale.

``TernaryLinear`` keeps a full-precision latent weight and trains it. Its forward pass uses
``round(w / s)`` clipped to [-1, 1], times ``s``, where ``s`` is the mean absolute value
(absmean) of the latent weights sharing it: the whole matrix, or a group of consecutive weights
in a row, as in published 1.58-bit training. The backward pass treats that rounding as the
identity (a straight-through estimator), so the latent weight receives the gradient of the
weight the layer used.

``export`` packs the ternary weights of a trained checkpoint as 2-bit integers with their scales,
in the quantized checkpoint format of ``quantize``, so ``evaluate``, ``translate`` and
``backtranslate`` read it as they read any other checkpoint.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import torch
import torch.nn.functional as F
from torch import nn

from training.mt import quantize
from training.mt.common import MtError, sha256_file

METHOD = "trained-ternary"
BITS = 2
EPSILON = 1e-5
FULL_PRECISION = (
    "the token embedding, which is also the output layer, the position embedding, the layer "
    "norms and the biases"
)


def scale_rule(group_size: int | None) -> str:
    """How the weights of a ternary matrix share scales, in words."""
    if group_size is None:
        return "one absmean scale per matrix"
    return f"one absmean scale per group of {group_size} consecutive weights in a row"


def label(group_size: int | None) -> str:
    """The name of a ternary export: ``ternary`` with a scale per matrix, or ``ternary-g128``."""
    return "ternary" if group_size is None else f"ternary-g{group_size}"


def ternarize(
    weight: torch.Tensor, group_size: int | None = None
) -> tuple[torch.Tensor, torch.Tensor]:
    """The ternary values of ``weight`` [rows, columns] and the scales they are multiplied by.

    The values have the shape of ``weight`` and are each -1, 0 or +1. The scales are [1, 1] when
    the whole matrix shares one, otherwise [rows, columns // group_size]; ``group_size`` must
    divide ``columns``. A scale is the mean absolute weight it covers, at least ``EPSILON``.
    """
    rows, columns = weight.shape
    group = columns if group_size is None else group_size
    if group < 1 or columns % group:
        raise ValueError(f"a group of {group_size} weights does not divide a row of {columns}")
    if group_size is None:
        scales = weight.abs().mean().clamp(min=EPSILON).reshape(1, 1)
    else:
        scales = weight.abs().reshape(rows, -1, group).mean(dim=-1).clamp(min=EPSILON)
    grouped = weight.reshape(rows, -1, group)
    values = torch.round(grouped / scales.unsqueeze(-1)).clamp(-1, 1)
    return values.reshape(rows, columns), scales


def ternary_weight(weight: torch.Tensor, group_size: int | None = None) -> torch.Tensor:
    """The weight a ternary layer computes with: each ternary value times its scale."""
    rows, columns = weight.shape
    values, scales = ternarize(weight, group_size)
    group = columns if group_size is None else group_size
    return (values.reshape(rows, -1, group) * scales.unsqueeze(-1)).reshape(rows, columns)


class TernaryLinear(nn.Linear):
    """A linear layer whose forward pass uses ternary weights.

    ``weight`` holds the full-precision latent weights the optimiser updates; the parameter names
    are those of ``nn.Linear``, so a float32 checkpoint loads into it unchanged. The bias stays
    full precision.
    """

    def __init__(
        self,
        in_features: int,
        out_features: int,
        bias: bool = True,
        *,
        group_size: int | None = None,
    ):
        if group_size is not None and (group_size < 1 or in_features % group_size):
            raise ValueError(
                f"a group of {group_size} weights does not divide a row of {in_features}"
            )
        super().__init__(in_features, out_features, bias)
        self.group_size = group_size

    def ternary(self) -> tuple[torch.Tensor, torch.Tensor]:
        """The ternary values (int8) and float32 scales [rows, groups] the forward pass uses.

        A matrix with one scale gives it once per row, the layout ``quantize`` stores.
        """
        values, scales = ternarize(self.weight.detach().float(), self.group_size)
        rows = values.shape[0]
        return values.to(torch.int8), scales.expand(rows, scales.shape[1]).contiguous()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        latent = self.weight
        used = ternary_weight(latent, self.group_size)
        # Straight-through: the value is exactly ``used`` (``latent - latent.detach()`` is 0) and
        # the gradient reaches ``latent`` unchanged.
        return F.linear(x, used.detach() + (latent - latent.detach()), self.bias)

    def extra_repr(self) -> str:
        return f"{super().extra_repr()}, ternary, group_size={self.group_size}"


def layout(model: nn.Module) -> dict[str, list[str]]:
    """The names of the weights ``model`` computes with as ternary and of every tensor kept in
    full precision, each sorted."""
    ternary = {
        f"{name}.weight"
        for name, module in model.named_modules()
        if isinstance(module, TernaryLinear)
    }
    return {
        "ternary": sorted(ternary),
        "full_precision": sorted(name for name in model.state_dict() if name not in ternary),
    }


def run_record(
    model: nn.Module, group_size: int | None, init_from: dict[str, Any] | None
) -> dict[str, Any]:
    """What a ternary run records about its weights: the route, the scales and the layers kept
    in full precision."""
    names = layout(model)
    return {
        "route": "from scratch" if init_from is None else "quantization-aware training",
        "init_from": init_from,
        "scales": scale_rule(group_size),
        "group_size": group_size,
        "ternary_tensors": names["ternary"],
        "full_precision_tensors": names["full_precision"],
    }


def export(checkpoint: Path) -> dict[str, Any]:
    """Write the packed ternary variant of ``checkpoint`` beside it and say what was written.

    Each ternary weight is stored as a 2-bit integer with its scale; every other tensor is kept
    as float32. The export's ``model_args`` build plain linear layers: its weights already are
    ternary values times their scales, and ternarizing them again would change the scales.
    """
    from training.mt.train import load_checkpoint

    model, state = load_checkpoint(checkpoint)
    if "quantization" in state:
        raise MtError(
            f"{checkpoint} is already packed: export the checkpoint the ternary run wrote instead"
        )
    arguments = state["model_args"]
    if not arguments.get("ternary"):
        raise MtError(
            f"{checkpoint} was not trained with ternary weights: `quantize` makes integer weights "
            "from a float32 checkpoint"
        )
    group = arguments.get("ternary_group_size")
    layers = {
        f"{name}.weight": module
        for name, module in model.named_modules()
        if isinstance(module, TernaryLinear)
    }
    weights: dict[str, Any] = {}
    sizes = {"ternary": 0, "full_precision": 0}
    counted: set[int] = set()
    for name, tensor in model.state_dict().items():
        layer = layers.get(name)
        if layer is None:
            weights[name] = tensor
            if tensor.data_ptr() not in counted:
                counted.add(tensor.data_ptr())
                sizes["full_precision"] += tensor.numel() * tensor.element_size()
            continue
        values, scales = layer.ternary()
        rows, columns = values.shape
        entry = {
            "shape": [rows, columns],
            "bits": BITS,
            "group_size": columns if group is None else group,
            "values": quantize.pack(values, BITS).contiguous(),
            "scales": scales,
        }
        weights[name] = entry
        sizes["ternary"] += entry["values"].numel() + scales.numel() * scales.element_size()
    state.update(
        {
            "version": quantize.QUANTIZED_VERSION,
            "model_args": {**arguments, "ternary": False, "ternary_group_size": None},
            "model": weights,
            "quantization": {
                "method": METHOD,
                "bits": BITS,
                "group_size": group,
                "scales": scale_rule(group),
                "from_checkpoint": {"file": checkpoint.name, "sha256": sha256_file(checkpoint)},
                "tensors": sorted(layers),
                "full_precision": sorted(name for name in weights if name not in layers),
                "bytes": sizes,
            },
        }
    )
    path = checkpoint.with_name(f"{checkpoint.stem}.{label(group)}.pt")
    torch.save(state, path)
    return {
        "file": path.name,
        "sha256": sha256_file(path),
        "bytes": path.stat().st_size,
        "quantization": state["quantization"],
    }
