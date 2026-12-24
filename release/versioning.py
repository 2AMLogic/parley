"""How releases are versioned: the tag a release gets in the repository, and the dataset version a
model card names.

A model card names the exact Parley release its model was trained on, by the ``name`` and
``version`` of that release's manifest, or says that no Parley release was used and lists its
sources instead. The field is the card's YAML front matter, where a model host reads a card's
metadata, so the rule holds for a card written by hand as for one a run record generates.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import yaml

SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$")
DATASET = "parley-dataset"
SOURCES = "parley-sources"
NONE = "none"
LICENCE = "cc-by-4.0"
FRONT = "---"


def tag_for(kind: str, version: str, name: str | None = None) -> str:
    """The tag of a release in the repository: ``dataset-v0.1.0``, or ``model-<name>-v0.1.0``.

    A dataset is one series of releases, so its version alone tells them apart; a model is named
    too, since each model has versions of its own.
    """
    if kind == "dataset":
        return f"dataset-v{version}"
    if kind == "model":
        if name is None:
            raise ValueError("a model release is tagged by its name and its version")
        return f"model-{name}-v{version}"
    raise ValueError(f"a release is of kind dataset or model, not {kind!r}")


def front_matter(dataset: dict[str, str] | None, sources: Sequence[str]) -> str:
    """The front matter a model card starts with.

    ``dataset`` is the ``name`` and ``version`` of the Parley release the model's training pairs
    came from, or ``None`` when no Parley release was used; ``sources`` the ids in ``sources.yml``
    of what it was trained on. A card that starts with this passes ``card_problems``.
    """
    lines = [FRONT, f"license: {LICENCE}"]
    if dataset is None:
        lines.append(f"{DATASET}: {NONE}")
    else:
        lines += [f"{DATASET}:", f"  name: {dataset['name']}", f"  version: {dataset['version']}"]
    lines.append(f"{SOURCES}:" if sources else f"{SOURCES}: []")
    lines += [f"  - {source}" for source in sources]
    return "\n".join([*lines, FRONT]) + "\n"


def card_problems(card: str) -> list[str]:
    """Why a model card names no exact dataset version; nothing when it names one.

    The card's front matter, the block it starts with, must hold a ``parley-dataset`` field that
    is either a release's ``name`` and ``version`` or ``none``; a model that names no release
    must list its sources under ``parley-sources``. A card with neither is refused, so a model
    trained on Parley data passes only by naming the release it was trained on.
    """
    data, problem = _front_matter(card)
    if problem:
        return [problem]
    if DATASET not in data:
        return [
            f"the card's front matter has no `{DATASET}` field: name the Parley release the model "
            f"was trained on by its `name` and `version`, or write `{NONE}` and list the sources "
            f"under `{SOURCES}`"
        ]
    problems = _dataset_problems(data[DATASET])
    sources = data.get(SOURCES)
    if data[DATASET] == NONE and not sources:
        problems.append(
            f"`{NONE}` says that no Parley release was used, so `{SOURCES}` must list the sources "
            "the model was trained on"
        )
    if SOURCES in data:
        problems += _sources_problems(sources)
    return problems


def _front_matter(card: str) -> tuple[dict[str, Any], str | None]:
    """The mapping in the card's front matter, or why it cannot be read."""
    lines = card.splitlines()
    if not lines or lines[0].strip() != FRONT:
        return {}, "the card has no front matter, so it names no dataset version"
    end = next((n for n in range(1, len(lines)) if lines[n].strip() == FRONT), None)
    if end is None:
        return {}, f"the card's front matter does not end with `{FRONT}`"
    try:
        data = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as error:
        return {}, f"the card's front matter is not YAML: {error}"
    if not isinstance(data, dict):
        return {}, "the card's front matter is not a mapping"
    return data, None


def _dataset_problems(value: Any) -> list[str]:
    if value == NONE:
        return []
    if not isinstance(value, dict) or set(value) != {"name", "version"}:
        return [
            f"`{DATASET}` must hold a release's `name` and `version` together, or be `{NONE}`; "
            f"it is {value!r}"
        ]
    problems = []
    for field, pattern, what in (
        (
            "name",
            SLUG,
            "a release name, which is lower-case letters and digits separated by single hyphens",
        ),
        ("version", VERSION, "a release version, which is three numbers such as 0.1.0"),
    ):
        if not _matches(value[field], pattern):
            problems.append(f"`{DATASET}`: {field} {value[field]!r} is not {what}")
    return problems


def _sources_problems(value: Any) -> list[str]:
    if isinstance(value, list) and all(_matches(one, None) for one in value):
        return []
    return [f"`{SOURCES}` must be a list of source ids, not {value!r}"]


def _matches(value: Any, pattern: re.Pattern[str] | None) -> bool:
    """Whether ``value`` is text that is not blank, and has ``pattern`` when one is given."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and (pattern is None or pattern.fullmatch(value) is not None)
    )
