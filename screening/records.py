"""Read a release's records: its manifest, and the session record each of its items names."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

from sources.datafiles import DataFileError, read_documents

MANIFEST = "manifest.json"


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
        and isinstance(item.get("path"), str)
        for item in items
    ):
        return None, f"{Path(release) / MANIFEST}: items must list sessions by id and path"
    return document, None


def session_records(
    release: Path, manifest: dict[str, Any]
) -> Iterator[tuple[str, dict[str, Any] | None, str | None]]:
    """``(id, record, problem)`` for each session the manifest lists, in its order.

    A record that cannot be read, or that is not a session record, comes back as ``None`` with a
    problem naming it.
    """
    for item in manifest["items"]:
        path = Path(release) / item["path"]
        record, problem = read_record(path)
        if record is not None and (
            not isinstance(record, dict)
            or record.get("id") != item["id"]
            or not isinstance(record.get("segments"), list)
        ):
            problem = f"{path}: is not the session record of {item['id']}"
            record = None
        yield item["id"], record, problem
