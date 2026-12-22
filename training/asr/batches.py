"""Batches are packed by seconds of audio, and utterances of a similar length travel together."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence

from training.asr.corpus import Utterance


def select(
    utterances: Sequence[Utterance],
    *,
    min_seconds: float = 0.0,
    max_seconds: float = math.inf,
) -> tuple[list[Utterance], list[Utterance]]:
    """Split a list into the utterances within both limits and those outside."""
    kept = [row for row in utterances if min_seconds <= row.seconds <= max_seconds]
    dropped = [row for row in utterances if not min_seconds <= row.seconds <= max_seconds]
    return kept, dropped


def training_batches(
    utterances: Sequence[Utterance],
    *,
    seed: int,
    batch_seconds: float,
    bucket_batches: int = 20,
) -> list[list[int]]:
    """The index lists of one epoch: shuffled, yet each batch of nearly equal lengths.

    The utterances are shuffled, dealt into buckets holding a few batches' worth of audio, and
    sorted by length inside a bucket before being packed. The batch order is shuffled too.
    """
    for row in utterances:
        if not row.seconds <= batch_seconds:
            raise ValueError(
                f"utterance {row.id} lasts {row.seconds} seconds, more than one batch of "
                f"{batch_seconds}"
            )
    order = list(range(len(utterances)))
    random.Random(seed).shuffle(order)
    batches = []
    bucket: list[int] = []
    filled = 0.0
    for index in order:
        seconds = utterances[index].seconds
        if bucket and filled + seconds > bucket_batches * batch_seconds:
            batches.extend(_pack(_by_length(bucket, utterances), utterances, batch_seconds))
            bucket, filled = [], 0.0
        bucket.append(index)
        filled += seconds
    batches.extend(_pack(_by_length(bucket, utterances), utterances, batch_seconds))
    random.Random(seed + 1).shuffle(batches)
    return batches


def evaluation_batches(utterances: Sequence[Utterance], batch_seconds: float) -> list[list[int]]:
    """The index lists of a pass over a list, shortest first, so each batch packs tightly."""
    return _pack(_by_length(range(len(utterances)), utterances), utterances, batch_seconds)


def _by_length(order: Sequence[int], utterances: Sequence[Utterance]) -> list[int]:
    return sorted(order, key=lambda index: utterances[index].seconds)


def _pack(
    order: Sequence[int], utterances: Sequence[Utterance], batch_seconds: float
) -> list[list[int]]:
    batches = []
    batch: list[int] = []
    filled = 0.0
    for index in order:
        seconds = utterances[index].seconds
        if batch and filled + seconds > batch_seconds:
            batches.append(batch)
            batch, filled = [], 0.0
        batch.append(index)
        filled += seconds
    if batch:
        batches.append(batch)
    return batches
