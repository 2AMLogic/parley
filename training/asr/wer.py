"""Word error rate: the count of wrong words over the count of reference words, for a corpus."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class WerResult:
    """Errors summed over every utterance, and the rate that follows from them."""

    utterances: int
    words: int
    substitutions: int
    deletions: int
    insertions: int

    @property
    def errors(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    @property
    def wer(self) -> float:
        """Substitutions, deletions and insertions per reference word; NaN when there is none."""
        return self.errors / self.words if self.words else math.nan


def errors(reference: str, hypothesis: str) -> tuple[int, int, int]:
    """Substitutions, deletions and insertions that turn ``reference`` into ``hypothesis``."""
    ref = reference.split()
    hyp = hypothesis.split()
    if ref == hyp:
        return (0, 0, 0)
    start = 0
    while start < len(ref) and start < len(hyp) and ref[start] == hyp[start]:
        start += 1
    end = 0
    while end < len(ref) - start and end < len(hyp) - start and ref[-1 - end] == hyp[-1 - end]:
        end += 1
    ref = ref[start : len(ref) - end]
    hyp = hyp[start : len(hyp) - end]
    if not ref:
        return (0, 0, len(hyp))
    if not hyp:
        return (0, len(ref), 0)

    previous = [(0, count, 0) for count in range(len(ref) + 1)]
    for hyp_index, hyp_word in enumerate(hyp, start=1):
        current = [(hyp_index, 0, hyp_index)]
        for ref_index, ref_word in enumerate(ref, start=1):
            if hyp_word == ref_word:
                best = previous[ref_index - 1]
            else:
                best = _smallest(
                    _plus(previous[ref_index - 1], (1, 0, 0)),
                    _plus(previous[ref_index], (0, 1, 0)),
                    _plus(current[ref_index - 1], (0, 0, 1)),
                )
            current.append(best)
        previous = current
    return previous[-1]


def _plus(counts: tuple[int, int, int], more: tuple[int, int, int]) -> tuple[int, int, int]:
    return (counts[0] + more[0], counts[1] + more[1], counts[2] + more[2])


def _smallest(*counts: tuple[int, int, int]) -> tuple[int, int, int]:
    return min(counts, key=lambda item: sum(item))


def word_error_rate(references: Sequence[str], hypotheses: Sequence[str]) -> WerResult:
    """The corpus rate: errors summed over all utterances, over all reference words."""
    if len(references) != len(hypotheses):
        raise ValueError("references and hypotheses must have the same length")
    substitutions = deletions = insertions = words = 0
    for reference, hypothesis in zip(references, hypotheses, strict=True):
        found = errors(reference, hypothesis)
        substitutions += found[0]
        deletions += found[1]
        insertions += found[2]
        words += len(reference.split())
    return WerResult(len(references), words, substitutions, deletions, insertions)
