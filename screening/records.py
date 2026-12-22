"""Read a release's records: its manifest, and the session record each of its items names."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from screening.state import FIELDS
from sources.datafiles import DataFileError, read_documents

MANIFEST = "manifest.json"


def _relative_path(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and not (Path(value).is_absolute() or ".." in Path(value).parts)
    )


def read_record(path: Path) -> tuple[Any, str | None]:
    """The JSON value ``path`` holds, or a problem that says why it could not be read."""
    if not path.is_file():
        return None, f"{path}: not found"
    try:
        documents = read_documents(path)
    except DataFileError as error:
        return None, f"{path}: {error}"
    if not documents:
        return None, f"{path}: holds no record"
    return documents[0][1], None


def read_manifest(release: Path) -> tuple[dict[str, Any] | None, str | None]:
    """The manifest at the top of ``release``, or a problem that says why it could not be read."""
    document, problem = read_record(Path(release) / MANIFEST)
    if problem:
        return None, problem
    items = document.get("items") if isinstance(document, dict) else None
    if not isinstance(items, list) or not all(
        isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and re.fullmatch(r"SE[0-9]{4}", item["id"])
        and _relative_path(item.get("path"))
        for item in items
    ):
        return None, f"{Path(release) / MANIFEST}: items must list sessions by id and path"
    if len({item["id"] for item in items}) != len(items):
        return None, f"{Path(release) / MANIFEST}: duplicate session id"
    return document, None


def _is_session(record: Any, sid: str) -> bool:
    """Whether ``record`` is a session record of ``sid`` with every field screening reads."""
    if not isinstance(record, dict) or record.get("id") != sid:
        return False
    try:
        for segment in record["segments"]:
            if not (
                isinstance(segment["id"], str)
                and isinstance(segment["track"], str)
                and _number(segment["start"])
                and _number(segment["end"])
                and all(isinstance(segment[name]["text"], str) for name in FIELDS)
            ):
                return False
        return all(
            isinstance(track["id"], str)
            and _relative_path(track["audio"])
            and _number(track["sample_rate"])
            and _number(track["duration"])
            for track in record["tracks"]
        )
    except (KeyError, TypeError):
        return False


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def read_session(path: Path, sid: str) -> tuple[dict[str, Any] | None, str | None]:
    record, problem = read_record(path)
    if not problem and not _is_session(record, sid):
        return None, f"{path}: is not the session record of {sid}"
    return record, problem


def session_records(
    release: Path, manifest: dict[str, Any]
) -> Iterator[tuple[str, dict[str, Any] | None, str | None]]:
    """``(id, record, problem)`` for each session the manifest lists, in its order.

    A record that cannot be read, or that is not a session record with the fields screening reads,
    comes back as ``None`` with a problem naming it.
    """
    for item in manifest["items"]:
        path = Path(release) / item["path"]
        record, problem = read_session(path, item["id"])
        yield item["id"], record, problem
