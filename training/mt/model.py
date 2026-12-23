"""A small encoder-decoder transformer that caches keys and values while decoding.

The same code trains on a GPU and translates single sentences on a CPU; the target is small
enough for real-time use, which ``evaluate`` measures.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

import torch
import torch.nn.functional as F
from torch import nn

from training.mt.common import BOS, EOS, PAD
from training.mt.ternary import TernaryLinear

Linear = Callable[[int, int], nn.Module]


@dataclass
class Cache:
    """What one decoder layer keeps between decoding steps."""

    self_key: torch.Tensor | None = None
    self_value: torch.Tensor | None = None
    cross_key: torch.Tensor | None = None
    cross_value: torch.Tensor | None = None


class Attention(nn.Module):
    def __init__(self, d_model: int, heads: int, dropout: float, linear: Linear = nn.Linear):
        super().__init__()
        if d_model % heads:
            raise ValueError("d_model must be divisible by heads")
        self.heads = heads
        self.d_head = d_model // heads
        self.query = linear(d_model, d_model)
        self.key = linear(d_model, d_model)
        self.value = linear(d_model, d_model)
        self.output = linear(d_model, d_model)
        self.dropout = nn.Dropout(dropout)

    def _split(self, tensor: torch.Tensor) -> torch.Tensor:
        batch, time, _ = tensor.shape
        return tensor.view(batch, time, self.heads, self.d_head).transpose(1, 2)

    def forward(
        self,
        query: torch.Tensor,
        memory: torch.Tensor,
        mask: torch.Tensor | None,
        cache: Cache | None = None,
        *,
        cross: bool = False,
    ) -> torch.Tensor:
        q = self._split(self.query(query))
        if cross and cache is not None and cache.cross_key is not None:
            key, value = cache.cross_key, cache.cross_value
        else:
            key = self._split(self.key(memory))
            value = self._split(self.value(memory))
            if cross and cache is not None:
                cache.cross_key, cache.cross_value = key, value
        if not cross and cache is not None:
            if cache.self_key is not None:
                key = torch.cat([cache.self_key, key], dim=2)
                value = torch.cat([cache.self_value, value], dim=2)
            cache.self_key, cache.self_value = key, value
        scores = q @ key.transpose(-2, -1) / math.sqrt(self.d_head)
        if mask is not None:
            scores = scores.masked_fill(mask, torch.finfo(scores.dtype).min)
        weights = self.dropout(F.softmax(scores, dim=-1))
        joined = (weights @ value).transpose(1, 2)
        return self.output(joined.reshape(query.shape))


class FeedForward(nn.Module):
    def __init__(self, d_model: int, d_ff: int, dropout: float, linear: Linear = nn.Linear):
        super().__init__()
        self.layers = nn.Sequential(
            linear(d_model, d_ff), nn.GELU(), nn.Dropout(dropout), linear(d_ff, d_model)
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.layers(x)


class EncoderLayer(nn.Module):
    def __init__(
        self, d_model: int, heads: int, d_ff: int, dropout: float, linear: Linear = nn.Linear
    ):
        super().__init__()
        self.self_attention = Attention(d_model, heads, dropout, linear)
        self.feed_forward = FeedForward(d_model, d_ff, dropout, linear)
        self.norm1 = nn.LayerNorm(d_model)
        self.norm2 = nn.LayerNorm(d_model)

    def forward(self, x: torch.Tensor, padding: torch.Tensor) -> torch.Tensor:
        h = self.norm1(x)
        x = x + self.self_attention(h, h, padding)
        return x + self.feed_forward(self.norm2(x))


class DecoderLayer(nn.Module):
    def __init__(
        self, d_model: int, heads: int, d_ff: int, dropout: float, linear: Linear = nn.Linear
    ):
        super().__init__()
        self.self_attention = Attention(d_model, heads, dropout, linear)
        self.cross_attention = Attention(d_model, heads, dropout, linear)
        self.feed_forward = FeedForward(d_model, d_ff, dropout, linear)
        self.norm1 = nn.LayerNorm(d_model)
        self.norm2 = nn.LayerNorm(d_model)
        self.norm3 = nn.LayerNorm(d_model)

    def forward(
        self,
        x: torch.Tensor,
        memory: torch.Tensor,
        causal: torch.Tensor | None,
        padding: torch.Tensor,
        cache: Cache | None = None,
    ) -> torch.Tensor:
        h = self.norm1(x)
        x = x + self.self_attention(h, h, causal, cache)
        h = self.norm2(x)
        x = x + self.cross_attention(h, memory, padding, cache, cross=True)
        return x + self.feed_forward(self.norm3(x))


class TinyTransformer(nn.Module):
    """Pre-norm encoder and decoder sharing one embedding, also used as the output layer.

    With ``ternary``, every attention and feed-forward matrix is a ``TernaryLinear``, with one
    scale per matrix or, given ``ternary_group_size``, one per group of that many consecutive
    weights in a row. The embeddings, which include the output layer, the norms and the biases
    stay full precision.
    """

    def __init__(
        self,
        vocab_size: int,
        d_model: int,
        layers: int,
        heads: int,
        d_ff: int,
        dropout: float = 0.1,
        max_length: int = 512,
        ternary: bool = False,
        ternary_group_size: int | None = None,
    ):
        super().__init__()
        if ternary_group_size is not None and not ternary:
            raise ValueError("ternary_group_size needs ternary weights")
        linear: Linear = (
            partial(TernaryLinear, group_size=ternary_group_size) if ternary else nn.Linear
        )
        self.pad_id = PAD
        self.max_length = max_length
        self.d_model = d_model
        self.embed = nn.Embedding(vocab_size, d_model, padding_idx=PAD)
        self.position = nn.Embedding(max_length, d_model)
        self.dropout = nn.Dropout(dropout)
        self.encoder = nn.ModuleList(
            [EncoderLayer(d_model, heads, d_ff, dropout, linear) for _ in range(layers)]
        )
        self.decoder = nn.ModuleList(
            [DecoderLayer(d_model, heads, d_ff, dropout, linear) for _ in range(layers)]
        )
        self.norm = nn.LayerNorm(d_model)
        self.head = nn.Linear(d_model, vocab_size, bias=False)
        self.head.weight = self.embed.weight
        nn.init.normal_(self.embed.weight, std=d_model**-0.5)
        with torch.no_grad():
            self.embed.weight[PAD].zero_()

    def parameter_count(self) -> int:
        return sum(parameter.numel() for parameter in self.parameters())

    def _embed_tokens(self, ids: torch.Tensor, offset: int) -> torch.Tensor:
        time = ids.shape[1]
        if offset + time > self.max_length:
            raise ValueError(
                f"a sequence of {offset + time} tokens exceeds the {self.max_length} the model has"
            )
        positions = torch.arange(offset, offset + time, device=ids.device)
        return self.dropout(self.embed(ids) * math.sqrt(self.d_model) + self.position(positions))

    def encode(self, source: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """Encoder output for ``source`` [batch, time] and its padding mask (True where padded)."""
        padding = (source == self.pad_id)[:, None, None, :]
        x = self._embed_tokens(source, 0)
        for layer in self.encoder:
            x = layer(x, padding)
        return self.norm(x), padding

    def decode(
        self,
        target: torch.Tensor,
        memory: torch.Tensor,
        padding: torch.Tensor,
        caches: list[Cache] | None = None,
        offset: int = 0,
    ) -> torch.Tensor:
        """Logits per target position. With ``caches``, ``target`` holds only the unseen tokens,
        which start at position ``offset``."""
        x = self._embed_tokens(target, offset)
        time = target.shape[1]
        causal = None
        if time > 1:
            causal = torch.ones(time, time, dtype=torch.bool, device=target.device).triu(1)[
                None, None
            ]
        for index, layer in enumerate(self.decoder):
            cache = caches[index] if caches is not None else None
            x = layer(x, memory, causal, padding, cache)
        return self.head(self.norm(x))

    def forward(self, source: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
        memory, padding = self.encode(source)
        return self.decode(target, memory, padding)

    @torch.no_grad()
    def generate(self, source: torch.Tensor, max_new_tokens: int) -> torch.Tensor:
        """Greedy output per source: up to ``max_new_tokens`` ids, ending in ``</s>`` or padded."""
        batch = source.shape[0]
        memory, padding = self.encode(source)
        caches = [Cache() for _ in self.decoder]
        token = torch.full((batch, 1), BOS, dtype=source.dtype, device=source.device)
        finished = torch.zeros(batch, dtype=torch.bool, device=source.device)
        outputs = []
        for step in range(max_new_tokens):
            logits = self.decode(token, memory, padding, caches, offset=step)[:, -1]
            logits[:, self.pad_id] = torch.finfo(logits.dtype).min
            chosen = logits.argmax(-1, keepdim=True)
            token = torch.where(finished[:, None], self.pad_id, chosen)
            outputs.append(token)
            finished = finished | (chosen[:, 0] == EOS)
            if bool(finished.all()):
                break
        return torch.cat(outputs, dim=1)
