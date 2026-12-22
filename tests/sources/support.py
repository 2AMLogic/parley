"""A small valid register, and helpers that write it, and data files, into a temporary tree."""

import yaml

ACCEPTED = "librispeech"
REJECTED = "paracrawl"
PENDING = "common-voice"

FIELDS = {
    "name": "LibriSpeech",
    "kind": "dataset",
    "version": "SLR12",
    "url": "https://example.org/librispeech",
    "licence": "CC-BY-4.0",
    "licence_statement": "License: CC BY 4.0",
    "licence_url": "https://example.org/librispeech",
    "licence_read_on": "2026-12-22",
}


def record(status, **overrides):
    """A valid record with the given status. Pass ``None`` to leave a field out."""
    values = {**FIELDS, "status": status}
    if status == "accepted":
        values["accepted_by"] = "operator ruling, issue #1 comment"
    if status == "rejected":
        values["rejected_reason"] = "Non-commercial licence."
    return {key: value for key, value in {**values, **overrides}.items() if value is not None}


def register_data():
    """Three sources, one per status."""
    return {
        "version": 1,
        "sources": {
            ACCEPTED: record("accepted"),
            REJECTED: record("rejected", name="ParaCrawl"),
            PENDING: record("pending", name="Common Voice"),
        },
    }


def dump(data):
    return yaml.safe_dump(data, sort_keys=False)


def write_register(root, text=None):
    """Write ``sources.yml`` into ``root``: the given text, or the default register."""
    path = root / "sources.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump(register_data()) if text is None else text, encoding="utf-8")
    return path


def write(root, relative, text):
    """Write a file at ``relative`` under ``root``, creating its directories."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path
