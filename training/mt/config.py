"""Training configurations: strict YAML, refused unless the source register accepts every input.

A config names each external input it uses under ``sources``. The licence gate (``sources.check``)
reads that key in CI; ``load`` runs the same gate before any stage of the pipeline runs. It says
under ``dataset`` which Parley release its training pairs came from, or ``none``, so that a model
card can name it and a model trained on Parley data cannot pass as one that was not. A config
stored by a run made before that key existed is still read (``Config.from_record``).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from release.versioning import NONE, SLUG, VERSION
from sources.check import check_documents
from sources.datafiles import DataFileError, read_documents
from sources.register import REGISTER_FILE, Register, RegisterError, load_register
from training.mt.common import MtError, register_root

DIRECTIONS = ("en-es", "es-en")
TEST_SETS = ("heldout", "un-test")
NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
MAX_LENGTH = 512

RULES: dict[str, dict[str, tuple]] = {
    "data": {
        "max_train_pairs": ("int", 2_000_000, 1, None),
        "min_chars": ("int", 3, 0, None),
        "max_chars": ("int", 1000, 1, None),
        "max_ratio": ("float", 2.5, 1.0, None),
        "dev_fraction": ("float", 0.0015, 0.0, 0.5),
        "test_fraction": ("float", 0.0015, 0.0, 0.5),
        "synthetic": ("path-or-null", None, None, None),
    },
    "vocab": {
        "size": ("int", 32_000, 260, None),
        "max_tokens": ("int", 120, 8, MAX_LENGTH - 2),
        "sample_pairs": ("int", 1_000_000, 1, None),
    },
    "model": {
        "d_model": ("int", 256, 16, 1024),
        "layers": ("int", 6, 1, 24),
        "heads": ("int", 8, 1, 64),
        "d_ff": ("int", 1024, 16, 8192),
        "dropout": ("float", 0.1, 0.0, 0.9),
        "ternary": ("bool", False, None, None),
        "ternary_group_size": ("int-or-null", None, 1, None),
    },
    "train": {
        "batch_tokens": ("int", 8192, 16, None),
        "max_steps": ("int", 60_000, 1, None),
        "warmup_steps": ("int", 4000, 0, None),
        "lr": ("float", 0.0005, 0.0, None),
        "weight_decay": ("float", 0.0001, 0.0, None),
        "label_smoothing": ("float", 0.1, 0.0, 0.9),
        "grad_clip": ("float", 1.0, 0.0, None),
        "validate_every": ("int", 1000, 1, None),
        "log_every": ("int", 100, 1, None),
        "init_from": ("path-or-null", None, None, None),
    },
    "eval": {
        "test_set": ("test-set", "heldout", None, None),
        "batch_sentences": ("int", 32, 1, None),
        "latency_sentences": ("int", 200, 0, None),
        "latency_threads": ("int", 4, 1, None),
    },
}
TOP_RULES: dict[str, tuple] = {
    "name": ("name", None, None, None),
    "direction": ("direction", None, None, None),
    "seed": ("int", 1234, 0, 2**32 - 1),
    "sources": ("sources", None, None, None),
    "dataset": ("dataset", None, None, None),
    "known_limits": ("text-list", [], None, None),
    "eval": ("section", None, None, None),
}


@dataclass(frozen=True)
class Config:
    """A validated configuration. ``raw`` holds every value, defaults filled in."""

    path: Path | None
    raw: dict[str, Any]

    @property
    def name(self) -> str:
        return self.raw["name"]

    @property
    def src(self) -> str:
        return self.raw["direction"].split("-")[0]

    @property
    def tgt(self) -> str:
        return self.raw["direction"].split("-")[1]

    @property
    def seed(self) -> int:
        return self.raw["seed"]

    @property
    def sources(self) -> list[str]:
        return list(self.raw["sources"])

    @property
    def dataset(self) -> dict[str, str] | None:
        """The Parley release the training pairs came from, by ``name`` and ``version``, or
        ``None`` when the config says, as ``none``, that no Parley release was used."""
        return None if self.raw["dataset"] == NONE else self.raw["dataset"]

    @property
    def known_limits(self) -> list[str]:
        return list(self.raw["known_limits"])

    @property
    def evaluation(self) -> dict[str, Any]:
        return self.raw["eval"]

    @classmethod
    def from_dict(cls, raw: Any, *, path: Path | None = None) -> Config:
        """Validate an already-loaded configuration; ``MtError`` lists what is wrong with it."""
        return _from_dict(raw, path=path)

    @classmethod
    def from_record(cls, raw: Any) -> Config:
        """The configuration stored in a run record or a checkpoint, validated as ``from_dict``
        validates it, except that ``dataset`` may be absent and then reads as ``none``.

        A record written without the key predates every Parley release, so none was used. A
        config file must still say so itself.
        """
        if isinstance(raw, dict) and "dataset" not in raw:
            raw = {**raw, "dataset": NONE}
        return _from_dict(raw)

    def __getattr__(self, section: str) -> dict[str, Any]:
        rules = object.__getattribute__(self, "raw")
        try:
            return rules[section]
        except KeyError:
            raise AttributeError(section) from None


def _check(where: str, value: Any, rule: tuple) -> None:
    kind, _, low, high = rule
    if kind == "int":
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif kind == "int-or-null":
        ok = value is None or (isinstance(value, int) and not isinstance(value, bool))
    elif kind == "float":
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    elif kind == "bool":
        ok = isinstance(value, bool)
    elif kind == "path-or-null":
        ok = value is None or (isinstance(value, str) and value.strip() != "")
    else:
        return
    if not ok:
        wanted = "true or false" if kind == "bool" else kind.replace("-", " ")
        raise MtError(f"{where} must be {wanted}, not {value!r}")
    if (
        kind in ("int", "int-or-null", "float")
        and value is not None
        and ((low is not None and value < low) or (high is not None and value > high))
    ):
        if low is not None and high is not None:
            span = f"between {low} and {high}"
        else:
            span = f"at least {low}" if low is not None else f"at most {high}"
        raise MtError(f"{where} must be {span}, not {value!r}")


def _section(raw: dict, name: str) -> dict[str, Any]:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise MtError(f"'{name}' must be a mapping of settings, not {value!r}")
    unknown = sorted(str(key) for key in value if key not in RULES[name])
    if unknown:
        raise MtError(
            f"unknown setting{'s' if len(unknown) > 1 else ''} in '{name}': {', '.join(unknown)}"
        )
    filled = dict(value)
    for key, rule in RULES[name].items():
        if key in filled:
            _check(f"{name}.{key}", filled[key], rule)
        else:
            filled[key] = rule[1]
    return filled


def _dataset(value: Any) -> str | dict[str, str]:
    """``none``, or the ``name`` and ``version`` of the Parley release the pairs came from.

    ``none`` is kept as written, so that a validated config reads the same when it is read back
    from a run record.
    """
    if value == NONE:
        return NONE
    if (
        isinstance(value, dict)
        and set(value) == {"name", "version"}
        and isinstance(value["name"], str)
        and SLUG.fullmatch(value["name"])
        and isinstance(value["version"], str)
        and VERSION.fullmatch(value["version"])
    ):
        return {"name": value["name"], "version": value["version"]}
    raise MtError(
        f"'dataset' must be `{NONE}`, or the name and version of the Parley release the training "
        "pairs came from, as its manifest has them"
    )


def _test_set(value: Any) -> Any:
    if value in TEST_SETS or (
        isinstance(value, dict)
        and set(value) == {"manifest"}
        and isinstance(value["manifest"], str)
        and value["manifest"].strip() != ""
    ):
        return value
    raise MtError("eval.test_set must be 'heldout', 'un-test' or {'manifest': <path>}")


def _from_dict(raw: Any, *, path: Path | None = None) -> Config:
    """Validate an already-loaded configuration, raising ``MtError`` that lists every problem."""
    where = str(path) if path is not None else "the configuration"
    if not isinstance(raw, dict):
        raise MtError(f"{where} must be a mapping")
    problems = []
    unknown = sorted(str(key) for key in raw if key not in TOP_RULES and key not in RULES)
    if unknown:
        problems.append(
            f"unknown top-level key{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}"
        )
    for key in ("name", "direction", "sources", "dataset"):
        if key not in raw:
            problems.append(f"'{key}' is missing")
    if problems:
        raise MtError(f"{where}: " + "; ".join(problems))

    filled: dict[str, Any] = {}
    filled["name"] = raw["name"]
    if not isinstance(filled["name"], str) or not NAME.fullmatch(filled["name"]):
        raise MtError(
            f"{where}: 'name' must be lower-case letters and digits separated by single hyphens"
        )
    if raw["direction"] not in DIRECTIONS:
        raise MtError(
            f"{where}: 'direction' must be one of {', '.join(DIRECTIONS)}, not {raw['direction']!r}"
        )
    filled["direction"] = raw["direction"]
    _check(f"{where}: seed", raw.get("seed", TOP_RULES["seed"][1]), TOP_RULES["seed"])
    filled["seed"] = raw.get("seed", TOP_RULES["seed"][1])
    sources = raw["sources"]
    if not isinstance(sources, list) or (not sources and raw["dataset"] == NONE):
        raise MtError(
            f"{where}: 'sources' must be a list of source ids, not {sources!r}; it may be empty "
            "only when 'dataset' names a Parley release"
        )
    for ref in sources:
        if not isinstance(ref, str) or not ref.strip():
            raise MtError(f"{where}: 'sources' must list source ids as text, not {ref!r}")
        if ref != ref.strip():
            raise MtError(
                f"{where}: 'sources' must list source ids without surrounding spaces, not {ref!r}"
            )
    filled["sources"] = list(dict.fromkeys(sources))
    try:
        filled["dataset"] = _dataset(raw["dataset"])
    except MtError as error:
        raise MtError(f"{where}: {error}") from None
    limits = raw.get("known_limits", [])
    if not isinstance(limits, list) or not all(
        isinstance(item, str) and item.strip() for item in limits
    ):
        raise MtError(f"{where}: 'known_limits' must be a list of sentences")
    filled["known_limits"] = list(limits)

    for section in RULES:
        try:
            filled[section] = _section(raw, section)
        except MtError as error:
            raise MtError(f"{where}: {error}") from None
    evaluation = filled["eval"]
    try:
        evaluation["test_set"] = _test_set(evaluation["test_set"])
    except MtError as error:
        raise MtError(f"{where}: {error}") from None
    if filled["train"]["lr"] <= 0:
        raise MtError(f"{where}: train.lr must be above zero")
    if filled["model"]["d_model"] % filled["model"]["heads"]:
        raise MtError(f"{where}: model.d_model must be divisible by model.heads")
    group = filled["model"]["ternary_group_size"]
    if group is not None and not filled["model"]["ternary"]:
        raise MtError(f"{where}: model.ternary_group_size needs model.ternary: true")
    for key in ("d_model", "d_ff"):
        if group is not None and filled["model"][key] % group:
            raise MtError(
                f"{where}: model.ternary_group_size must divide model.{key}, "
                "since a group of weights lies within one row"
            )
    if filled["data"]["min_chars"] >= filled["data"]["max_chars"]:
        raise MtError(f"{where}: data.min_chars must be below data.max_chars")
    if filled["data"]["dev_fraction"] + filled["data"]["test_fraction"] > 0.5:
        raise MtError(
            f"{where}: data.dev_fraction and data.test_fraction must add up to at most 0.5"
        )
    if filled["data"]["max_train_pairs"] < 2:
        raise MtError(f"{where}: data.max_train_pairs must be at least 2")
    return Config(path=path, raw=filled)


def load(path: Path, *, root: Path | None = None) -> Config:
    """Read, validate and gate the configuration at ``path``."""
    path = Path(path)
    documents = load_documents(path)
    if len(documents) != 1:
        raise MtError(f"{path} must hold exactly one YAML document")
    config = _from_dict(documents[0][1], path=path)
    gate(path, documents, root if root is not None else register_root(path.parent))
    return config


def load_documents(path: Path) -> list[tuple[str, Any]]:
    """The documents at ``path``, each with its place; ``MtError`` when it cannot be read."""
    try:
        return read_documents(path)
    except DataFileError as error:
        raise MtError(f"{path}: {error}") from None


def load_register_at(root: Path) -> Register:
    try:
        return load_register(root / REGISTER_FILE)
    except RegisterError as error:
        raise MtError(f"{REGISTER_FILE}: " + "; ".join(error.errors)) from None


def gate(path: Path, documents: Sequence[tuple[str, Any]], root: Path) -> None:
    """Refuse the ``documents`` read from ``path`` unless the register in ``root`` accepts them.

    Every id under a ``source`` or ``sources`` key in the documents is checked as the file gate
    checks it.
    """
    register = load_register_at(root)
    problems = check_documents(documents, register, label=str(path))
    if problems:
        raise MtError(f"{path} is refused by the licence gate:\n" + "\n".join(problems))
