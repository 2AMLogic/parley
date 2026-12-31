"""Read YAML and JSON data files strictly: a repeated key is an error, not a silent overwrite."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

YAML_SUFFIXES = (".yml", ".yaml")
JSON_SUFFIXES = (".json",)
JSON_LINES_SUFFIXES = (".jsonl", ".ndjson")
DATA_SUFFIXES = YAML_SUFFIXES + JSON_SUFFIXES + JSON_LINES_SUFFIXES


def display_path(path: str | Path, root: Path) -> str:
    """Show a path relative to root when it is lexically under root."""
    path = Path(path)
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


class DataFileError(ValueError):
    """A data file could not be read. The message says why; the caller names the file."""


class UniqueKeyLoader(yaml.SafeLoader):
    """A YAML loader that refuses a repeated mapping key; PyYAML keeps the last value."""


def _reject(problem: str, node: yaml.Node) -> yaml.YAMLError:
    return yaml.constructor.ConstructorError(None, None, problem, node.start_mark)


def _construct_mapping(loader, node, deep=False):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            repeated = key in mapping
        except TypeError:
            raise _reject(f"unhashable key {key!r}", key_node) from None
        if repeated:
            raise _reject(f"duplicate key {key!r}", key_node)
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def _unique_object(pairs):
    mapping = {}
    for key, value in pairs:
        if key in mapping:
            raise ValueError(f"duplicate key {key!r}")
        mapping[key] = value
    return mapping


def _compact(error: BaseException) -> str:
    return " ".join(str(error).split())


def _reason(error: OSError | UnicodeDecodeError) -> str:
    """Why the file could not be read, without the path the operating system adds to its error."""
    if isinstance(error, OSError) and error.strerror:
        return error.strerror
    return _compact(error)


def read_documents(path: Path) -> list[tuple[str, Any]]:
    """Each value the file holds with its place: ``""``, or ``line N`` for a JSON Lines file."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise DataFileError(f"cannot be read: {_reason(error)}") from error

    if path.suffix in YAML_SUFFIXES:
        try:
            return [("", document) for document in yaml.load_all(text, Loader=UniqueKeyLoader)]
        except (yaml.YAMLError, ValueError, OverflowError) as error:
            # PyYAML lets Python's own error through for a value it cannot build: a ValueError for
            # the date 2026-02-30, an OverflowError for the escape "\UFFFFFFFF".
            raise DataFileError(f"not valid YAML: {_compact(error)}") from error

    if path.suffix in JSON_SUFFIXES:
        try:
            return [("", json.loads(text, object_pairs_hook=_unique_object))]
        except ValueError as error:
            raise DataFileError(f"not valid JSON: {error}") from error

    documents = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line, object_pairs_hook=_unique_object)
        except ValueError as error:
            raise DataFileError(f"line {number} is not valid JSON: {error}") from error
        documents.append((f"line {number}", value))
    return documents
