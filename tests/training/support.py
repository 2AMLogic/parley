"""Fixtures for the machine-translation tests: a register, a tiny config and a synthetic corpus."""

from __future__ import annotations

import hashlib
import io
import shutil
import tarfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml

from training.mt.corpora import Download, Texts

REPO = Path(__file__).resolve().parents[2]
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
ENGLISH = (
    "the house is very big today we vote on report about climate and energy policy members "
    "welcome president thank you for coming to session this week"
).split()
SPANISH = (
    "la casa es muy grande hoy votamos sobre el informe acerca del clima y la política energética "
    "señorías bienvenido presidente gracias por venir a la sesión de esta semana"
).split()


def pair(number: int) -> tuple[str, str]:
    """A repeatable pseudo-sentence pair: the same number always gives the same pair."""
    words = 3 + number % 6
    src = " ".join(ENGLISH[(number * 7 + step * 3) % len(ENGLISH)] for step in range(words))
    tgt = " ".join(SPANISH[(number * 5 + step * 2) % len(SPANISH)] for step in range(words))
    return src, tgt


def install_register(root: Path) -> Path:
    """Copy the repository's source register into ``root`` so configs there are gated against it."""
    return Path(shutil.copy(REPO / "sources.yml", root / "sources.yml"))


CONFIG = {
    "name": "tiny-en-es",
    "direction": "en-es",
    "seed": 3,
    "sources": ["europarl"],
    "dataset": "none",
    "data": {
        "max_train_pairs": 1000,
        "min_chars": 1,
        "max_chars": 200,
        "dev_fraction": 0.1,
        "test_fraction": 0.1,
    },
    "vocab": {"size": 300, "max_tokens": 24, "sample_pairs": 1000},
    "model": {"d_model": 32, "layers": 1, "heads": 2, "d_ff": 64, "dropout": 0.0},
    "train": {
        "batch_tokens": 256,
        "max_steps": 5,
        "warmup_steps": 2,
        "lr": 0.01,
        "validate_every": 5,
        "log_every": 5,
    },
    "eval": {"test_set": "heldout", "batch_sentences": 8, "latency_sentences": 0},
}


def merged(config: dict, **overrides) -> dict:
    """``config`` with each section updated by the matching override.

    An override that is a mapping updates the section it names; any other replaces what the key
    held, as a key that is not a section is replaced by a mapping.
    """
    result = {
        key: dict(value) if isinstance(value, dict) else value for key, value in config.items()
    }
    for section, values in overrides.items():
        if values is None:
            result.pop(section, None)
        elif isinstance(values, dict) and isinstance(result.get(section), dict):
            result[section].update(values)
        else:
            result[section] = values
    return result


def write_config(root: Path, config: dict | None = None, name: str = "config.yml") -> Path:
    path = root / name
    path.write_text(yaml.safe_dump(config or CONFIG, sort_keys=False), encoding="utf-8")
    return path


@contextmanager
def reads_of(monkeypatch: pytest.MonkeyPatch, path: Path) -> Iterator[list[Path]]:
    """A list that collects every ``Path.read_text`` call made on ``path`` inside the block."""
    target = path.resolve()
    read_text = Path.read_text
    made: list[Path] = []

    def counting(self: Path, *args, **kwargs):
        if self.resolve() == target:
            made.append(self)
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting)
    yield made


def gzip_bytes(payload: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for member, text in payload.items():
            info = tarfile.TarInfo(member)
            info.size = len(text.encode("utf-8"))
            archive.addfile(info, io.BytesIO(text.encode("utf-8")))
    return buffer.getvalue()


def corpus(root: Path, pairs: int = 300, *, parts: int = 1) -> dict[str, Texts]:
    """A fetch recipe for a synthetic ``europarl`` corpus of ``pairs`` pairs in ``parts`` parts."""
    lines = [pair(number) for number in range(pairs)] + [pair(0), pair(1)]
    texts = {"corpus.en": "", "corpus.es": "", "corpus.ids": ""}
    for number, (src, tgt) in enumerate(lines):
        texts["corpus.en"] += src + "\n"
        texts["corpus.es"] += tgt + "\n"
        texts["corpus.ids"] += f"doc-{number // 5} en:1:1 es:1:1\n"
    data = gzip_bytes(texts)
    downloads = root / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    chunk = -(-len(data) // parts)
    files = []
    for index in range(parts):
        path = downloads / f"europarl.tgz.{index:02d}"
        path.write_bytes(data[index * chunk : (index + 1) * chunk])
        files.append(path)
    return {
        "europarl": Texts(
            downloads=tuple(
                Download(
                    path.as_uri(),
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                    path.stat().st_size,
                )
                for path in files
            ),
            members={"en": "corpus.en", "es": "corpus.es", "ids": "corpus.ids"},
        )
    }
