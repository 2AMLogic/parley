"""A CTC vocabulary: normalised text in, model ids out, and back.

An existing CTC head keeps its checkpoint's ids. A new head uses the training alphabet with
the blank at id 0. The word delimiter ``|`` is the space between words.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from pathlib import Path

BLANKS = ("<blank>", "<pad>")
UNKNOWN = "<unk>"
SPACE = "|"


class Vocabulary:
    """The symbols of one model, in id order."""

    def __init__(self, symbols: Sequence[str]) -> None:
        self.symbols = list(symbols)
        self.blank = _only(self.symbols, BLANKS, "blank")
        self.unk = _only(self.symbols, (UNKNOWN,), "unknown")
        self.space = _only(self.symbols, (SPACE,), "word delimiter")
        self._ids = {
            symbol: index
            for index, symbol in enumerate(self.symbols)
            if len(symbol) == 1 and symbol != SPACE
        }

    def __len__(self) -> int:
        return len(self.symbols)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Vocabulary) and other.symbols == self.symbols

    def encode(self, text: str) -> list[int]:
        """The id of each character of normalised ``text``; a space is the word delimiter."""
        return [self.space if char == " " else self._ids.get(char, self.unk) for char in text]

    def decode(self, ids: Iterable[int]) -> str:
        """Greedy CTC decoding: a symbol repeats until the id changes; blanks and specials drop."""
        kept = []
        previous = None
        for index in ids:
            index = int(index)
            if index == previous:
                continue
            previous = index
            symbol = self.symbols[index] if 0 <= index < len(self.symbols) else ""
            if len(symbol) == 1:
                kept.append(symbol)
        return " ".join("".join(" " if symbol == SPACE else symbol for symbol in kept).split())

    def to_dict(self) -> dict:
        return {"symbols": self.symbols}

    @classmethod
    def from_dict(cls, data: dict) -> Vocabulary:
        return cls(data["symbols"])

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> Vocabulary:
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))

    @classmethod
    def from_text(cls, texts: Iterable[str]) -> Vocabulary:
        """A from-scratch vocabulary holding every character of the normalised ``texts``."""
        characters = sorted({char for text in texts for char in text if char != " "})
        return cls(["<blank>", UNKNOWN, SPACE, *characters])


def _only(symbols: Sequence[str], candidates: tuple[str, ...], what: str) -> int:
    found = [index for index, symbol in enumerate(symbols) if symbol in candidates]
    if len(found) != 1:
        raise ValueError(f"a vocabulary needs exactly one {what} symbol, found {len(found)}")
    return found[0]
