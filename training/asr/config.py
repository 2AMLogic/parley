"""A training config names its model, every source it draws on, its data and its settings.

The licence gate (``python -m sources.check``) reads the same file; loading a config repeats the
check on its sources, so a config that names a source the register has not accepted cannot be run,
whatever machine it is on.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sources.datafiles import DataFileError, read_documents
from sources.register import (
    MODEL,
    PENDING,
    REGISTER_FILE,
    REJECTED,
    Register,
    RegisterError,
    Source,
    load_register,
)
from training.asr.normalise import LANGUAGES

SAMPLE_RATE = 16000
MODES = ("scratch", "pretrained")
PRECISIONS = ("auto", "bf16", "fp32")
REVISION = re.compile(r"[0-9a-f]{40}")


class ConfigError(ValueError):
    """A config cannot be used. The message says which field and why."""


@dataclass(frozen=True)
class InitConfig:
    """Where the weights start: from scratch, or from a checkpoint at a pinned revision."""

    mode: str
    source: str | None = None
    checkpoint: str | None = None
    revision: str | None = None


@dataclass(frozen=True)
class DataConfig:
    """The utterance lists, relative to the data root, and the lengths they are cut to."""

    sample_rate: int = SAMPLE_RATE
    train: tuple[str, ...] = ()
    dev: tuple[str, ...] = ()
    max_seconds: float = 30.0
    min_seconds: float = 1.0


@dataclass(frozen=True)
class ModelConfig:
    """A from-scratch model's size: wav2vec 2.0 base unless the config says otherwise."""

    hidden_size: int = 768
    num_hidden_layers: int = 12
    num_attention_heads: int = 12
    intermediate_size: int = 3072


@dataclass(frozen=True)
class TrainConfig:
    seed: int = 42
    epochs: int = 3
    learning_rate: float = 3.0e-5
    warmup_ratio: float = 0.1
    weight_decay: float = 0.01
    batch_seconds: float = 120.0
    grad_accumulation_steps: int = 1
    mask_time_prob: float = 0.05
    mask_feature_prob: float = 0.0
    freeze_feature_encoder: bool = True
    ctc_zero_infinity: bool = True
    precision: str = "auto"
    deterministic: bool = False


@dataclass(frozen=True)
class Config:
    """One training config, validated."""

    path: Path
    name: str
    language: str
    init: InitConfig
    sources: tuple[str, ...]
    data: DataConfig
    model: ModelConfig
    train: TrainConfig

    def to_dict(self) -> dict:
        """The config as it was validated, to save next to a checkpoint."""
        return {
            "name": self.name,
            "language": self.language,
            "init": _plain(self.init),
            "sources": list(self.sources),
            "data": _plain(self.data),
            "model": _plain(self.model),
            "train": _plain(self.train),
        }


def load_config(path: Path, register: Register | None = None) -> Config:
    """Read and validate the config at ``path``.

    ``register`` is the source register to check against; by default the ``sources.yml`` above
    ``path``.
    """
    path = Path(path)
    try:
        document = _document(path)
    except DataFileError as error:
        raise ConfigError(f"{path}: {error}") from error
    if register is None:
        register = _register_above(path)
    return _config(path, document, register)


def find_register(start: Path) -> Path | None:
    """The first ``sources.yml`` at or above ``start``."""
    for directory in (start, *start.resolve().parents):
        if (directory / REGISTER_FILE).is_file():
            return directory / REGISTER_FILE
    return None


def _document(path: Path) -> Mapping:
    documents = [document for _, document in read_documents(path) if document is not None]
    if len(documents) != 1:
        raise DataFileError("it must hold exactly one YAML document")
    if not isinstance(documents[0], Mapping):
        raise DataFileError("it must be a mapping of field names to values")
    return documents[0]


def _register_above(path: Path) -> Register:
    found = find_register(path.parent)
    if found is None:
        raise ConfigError(f"{path}: no {REGISTER_FILE} found above it")
    try:
        return load_register(found)
    except RegisterError as error:
        raise ConfigError(f"{found}: {error}") from error


def _config(path: Path, document: Mapping, register: Register) -> Config:
    where = str(path)

    def fail(problem: str) -> ConfigError:
        return ConfigError(f"{where}: {problem}")

    top = _section(
        document, ("name", "language", "init", "sources", "data", "train", "model"), fail
    )
    name = _text(top, "name", fail)
    language = _text(top, "language", fail)
    if language not in LANGUAGES:
        raise fail(f"language {language!r} has no normaliser; one of {', '.join(LANGUAGES)}")

    init = _init(top.get("init"), fail)
    sources = _sources(top.get("sources"), register, fail)
    if init.source is not None:
        if init.source not in sources:
            raise fail(f"the starting point {init.source!r} must also be listed under sources")
        _check_checkpoint(init, register.sources[init.source], fail)

    data = _data(top.get("data"), fail)
    model = _model(top.get("model"), init, fail)
    train = _train(top.get("train"), fail)
    if data.max_seconds > train.batch_seconds:
        raise fail(
            f"'data.max_seconds' ({data.max_seconds}) exceeds 'train.batch_seconds' "
            f"({train.batch_seconds})"
        )
    if data.min_seconds >= data.max_seconds:
        raise fail(
            f"'data.min_seconds' ({data.min_seconds}) must be below 'data.max_seconds' "
            f"({data.max_seconds})"
        )
    return Config(path, name, language, init, sources, data, model, train)


def _init(value: Any, fail) -> InitConfig:
    if value is None:
        raise fail("missing field 'init'")
    section = _section(value, ("mode", "source", "checkpoint", "revision"), fail)
    mode = _text(section, "mode", fail)
    if mode not in MODES:
        raise fail(f"init.mode {mode!r} is not one of {', '.join(MODES)}")
    init = InitConfig(mode=mode)
    if mode == "scratch":
        if "source" in section or "checkpoint" in section or "revision" in section:
            raise fail("a model from scratch takes no source, checkpoint or revision")
        return init
    for key in ("source", "checkpoint"):
        if key not in section:
            raise fail(f"a pretrained start needs init.{key}")
    revision = section.get("revision")
    if revision is None:
        raise fail("a pretrained start needs init.revision: the commit the run must use")
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        raise fail(f"init.revision must be the full 40-character commit hash, not {revision!r}")
    return InitConfig(
        mode,
        _text(section, "source", fail),
        _text(section, "checkpoint", fail),
        revision,
    )


def _check_checkpoint(init: InitConfig, source: Source, fail) -> None:
    if source.kind != MODEL:
        raise fail(f"{init.source!r} is a {source.kind} in {REGISTER_FILE}, not a model")
    if init.checkpoint != urlsplit(source.url).path.strip("/"):
        raise fail(
            f"the {REGISTER_FILE} record of {init.source!r} does not name {init.checkpoint!r}"
        )
    if init.revision != source.version.removeprefix("Hugging Face Hub revision "):
        raise fail(f"init.revision must match the version of {init.source!r} in {REGISTER_FILE}")


def _sources(value: Any, register: Register, fail) -> tuple[str, ...]:
    if value is None:
        raise fail("missing field 'sources'")
    if not isinstance(value, list):
        raise fail("'sources' must be a list of ids from " + REGISTER_FILE)
    sources = []
    for ref in value:
        if not isinstance(ref, str) or not ref.strip():
            raise fail(f"every source must be text, not {ref!r}")
        ref = ref.strip()
        source = register.get(ref)
        if source is None:
            raise fail(f"{ref!r} is not listed in {REGISTER_FILE}")
        if source.status == REJECTED:
            raise fail(f"{ref!r} is rejected in {REGISTER_FILE}: {source.rejected_reason}")
        if source.status == PENDING:
            raise fail(
                f"{ref!r} is pending in {REGISTER_FILE}, not accepted: it needs an operator ruling"
            )
        sources.append(ref)
    return tuple(sources)


def _data(value: Any, fail) -> DataConfig:
    if value is None:
        raise fail("missing field 'data'")
    section = _section(value, ("sample_rate", "train", "dev", "max_seconds", "min_seconds"), fail)
    sample_rate = section.get("sample_rate", SAMPLE_RATE)
    if sample_rate != SAMPLE_RATE:
        raise fail(f"the models are trained at {SAMPLE_RATE} Hz, not {sample_rate}")
    for key in ("train", "dev"):
        if key not in section:
            raise fail(f"a config needs data.{key}")
    train = _paths(section["train"], "data.train", fail)
    dev = _paths(section["dev"], "data.dev", fail)
    if not train:
        raise fail("'data.train' must name at least one utterance list")
    max_seconds = _number(section, "max_seconds", fail, default=30.0, positive=True, where="data")
    min_seconds = _number(section, "min_seconds", fail, default=1.0, positive=True, where="data")
    return DataConfig(sample_rate, train, dev, max_seconds, min_seconds)


def _paths(value: Any, where: str, fail) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise fail(f"{where!r} must be a list of paths relative to the data root")
    for item in value:
        path = Path(item)
        if path.is_absolute() or ".." in path.parts:
            raise fail(f"{where} path {item!r} must be relative to the data root")
    return tuple(value)


def _model(value: Any, init: InitConfig, fail) -> ModelConfig:
    if value is None:
        return ModelConfig()
    if init.mode != "scratch":
        raise fail(
            "a pretrained model takes its architecture from its checkpoint, not from 'model'"
        )
    section = _section(value, tuple(field.name for field in fields(ModelConfig)), fail)
    sizes = {
        field.name: _whole(section, field.name, fail, minimum=1)
        for field in fields(ModelConfig)
        if field.name in section
    }
    model = ModelConfig(**{**_plain(ModelConfig()), **sizes})
    if model.hidden_size % model.num_attention_heads:
        raise fail("'hidden_size' must divide by 'num_attention_heads'")
    return model


def _train(value: Any, fail) -> TrainConfig:
    if value is None:
        raise fail("missing field 'train'")
    section = _section(value, tuple(field.name for field in fields(TrainConfig)), fail)
    values = {
        "seed": _whole(section, "seed", fail, minimum=0),
        "epochs": _whole(section, "epochs", fail, minimum=1),
        "learning_rate": _number(section, "learning_rate", fail, positive=True),
        "warmup_ratio": _number(section, "warmup_ratio", fail, unit=True),
        "weight_decay": _number(section, "weight_decay", fail, minimum=0.0),
        "batch_seconds": _number(section, "batch_seconds", fail, positive=True),
        "grad_accumulation_steps": _whole(section, "grad_accumulation_steps", fail, minimum=1),
        "mask_time_prob": _number(section, "mask_time_prob", fail, unit=True),
        "mask_feature_prob": _number(section, "mask_feature_prob", fail, unit=True),
        "freeze_feature_encoder": _flag(section, "freeze_feature_encoder", fail),
        "ctc_zero_infinity": _flag(section, "ctc_zero_infinity", fail),
        "precision": _choice(section, "precision", PRECISIONS, fail),
        "deterministic": _flag(section, "deterministic", fail),
    }
    return TrainConfig(**values)


def _section(value: Any, allowed: tuple[str, ...], fail) -> Mapping:
    if not isinstance(value, Mapping):
        raise fail(f"it must be a mapping of field names to values, not {value!r}")
    for key in value:
        if key not in allowed:
            raise fail(f"unknown field {key!r}")
    return value


def _text(section: Mapping, key: str, fail) -> str:
    value = section.get(key)
    if not isinstance(value, str) or not value.strip():
        raise fail(f"{key!r} must be text, not {value!r}")
    return value.strip()


def _number(
    section: Mapping,
    key: str,
    fail,
    *,
    default=None,
    minimum=None,
    positive=False,
    unit=False,
    where: str = "",
) -> float:
    label = f"{where}.{key}" if where else key
    value = section.get(key, getattr(TrainConfig, key, default))
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise fail(f"{label!r} must be a number, not {value!r} (write 1.0e-4, not 1e-4)")
    if positive and value <= 0:
        raise fail(f"{label!r} must be greater than 0, not {value!r}")
    if minimum is not None and value < minimum:
        raise fail(f"{label!r} must be at least {minimum}, not {value!r}")
    if unit and not 0 <= value < 1:
        raise fail(f"{label!r} must be between 0 and 1, not {value!r}")
    return value


def _whole(section: Mapping, key: str, fail, *, minimum: int, where: str = "") -> int:
    label = f"{where}.{key}" if where else key
    value = section.get(key, getattr(TrainConfig, key, 0))
    if isinstance(value, bool) or not isinstance(value, int):
        raise fail(f"{label!r} must be a whole number, not {value!r}")
    if value < minimum:
        raise fail(f"{label!r} must be at least {minimum}, not {value!r}")
    return value


def _flag(section: Mapping, key: str, fail) -> bool:
    value = section.get(key, getattr(TrainConfig, key))
    if not isinstance(value, bool):
        raise fail(f"{key!r} must be true or false, not {value!r}")
    return value


def _choice(section: Mapping, key: str, choices: tuple[str, ...], fail) -> str:
    value = section.get(key, getattr(TrainConfig, key))
    if value not in choices:
        raise fail(f"{key!r} must be one of {', '.join(choices)}, not {value!r}")
    return value


def _plain(value) -> dict:
    return {
        field.name: list(getattr(value, field.name))
        if isinstance(getattr(value, field.name), tuple)
        else getattr(value, field.name)
        for field in fields(value)
    }
