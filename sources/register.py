"""Load and validate ``sources.yml``, the register of external sources and their rulings."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sources.datafiles import DataFileError, read_documents

REGISTER_FILE = "sources.yml"
REGISTER_VERSION = 1

ACCEPTED = "accepted"
REJECTED = "rejected"
PENDING = "pending"
STATUSES = (ACCEPTED, REJECTED, PENDING)

DATASET = "dataset"
MODEL = "model"
MODEL_OUTPUT = "model-output"
KINDS = (DATASET, MODEL, MODEL_OUTPUT)

SOURCE_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
TOP_LEVEL_FIELDS = ("version", "sources")
REQUIRED_TEXT = ("name", "version", "url", "licence", "licence_statement", "licence_url")
URL_FIELDS = ("url", "licence_url")
URL_SCHEMES = ("http://", "https://")
REQUIRED_FIELDS = REQUIRED_TEXT + ("kind", "licence_read_on", "status")
OPTIONAL_TEXT = ("accepted_by", "rejected_reason", "citation", "notes")
FIELDS = frozenset(REQUIRED_FIELDS + OPTIONAL_TEXT)


class RegisterError(ValueError):
    """The register does not follow its format. ``errors`` lists every problem found."""

    def __init__(self, errors):
        super().__init__("\n".join(errors))
        self.errors = list(errors)


@dataclass(frozen=True)
class Source:
    """One external source: what it is, what its licence says, and what was ruled about it."""

    id: str
    name: str
    kind: str
    version: str
    url: str
    licence: str
    licence_statement: str
    licence_url: str
    licence_read_on: str
    status: str
    accepted_by: str | None
    rejected_reason: str | None
    citation: str | None
    notes: str | None


@dataclass(frozen=True)
class Register:
    sources: dict[str, Source]

    def get(self, source_id: str) -> Source | None:
        """The source registered under ``source_id``, or ``None`` when none is."""
        return self.sources.get(source_id)


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _iso_date(value: object) -> str | None:
    if isinstance(value, dt.datetime):
        value = value.date()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value.strip()).isoformat()
        except ValueError:
            return None
    return None


def _text_problem(field: str, value: object) -> str | None:
    if not isinstance(value, str):
        return f"{field!r} must be text, not {type(value).__name__}"
    if not value.strip():
        return f"{field!r} must not be blank"
    return None


def _record_problems(source_id: str, record: object):
    if not SOURCE_ID.fullmatch(source_id):
        yield "the source id must be lower-case letters and digits separated by single hyphens"
    if not isinstance(record, Mapping):
        yield "the record must be a mapping of field names to values"
        return

    for key in record:
        if key not in FIELDS:
            yield f"unknown field {key!r}"

    for field in REQUIRED_TEXT:
        if field not in record:
            yield f"missing field {field!r}"
            continue
        problem = _text_problem(field, record[field])
        if problem is None and field in URL_FIELDS and not record[field].startswith(URL_SCHEMES):
            problem = f"{field!r} must be an http or https address"
        if problem is not None:
            yield problem

    kind, status = record.get("kind"), record.get("status")
    if kind not in KINDS:
        yield f"'kind' must be one of {', '.join(KINDS)}"
    if _iso_date(record.get("licence_read_on")) is None:
        yield "'licence_read_on' must be a date written as 2026-12-22"

    if status not in STATUSES:
        yield f"'status' must be one of {', '.join(STATUSES)}"
    else:
        if status == ACCEPTED and not _is_text(record.get("accepted_by")):
            yield (
                "an accepted source needs 'accepted_by' naming the operator ruling that accepted it"
            )
        if status == REJECTED and not _is_text(record.get("rejected_reason")):
            yield "a rejected source needs 'rejected_reason'"
        if status != ACCEPTED and "accepted_by" in record:
            yield "'accepted_by' belongs only on an accepted source"
        if status != REJECTED and "rejected_reason" in record:
            yield "'rejected_reason' belongs only on a rejected source"
        if status == ACCEPTED and kind == MODEL_OUTPUT:
            yield (
                "a model-output source can never be accepted: "
                "outside model output may not enter the data (CLAUDE.md rule 3)"
            )

    for field in OPTIONAL_TEXT:
        if field in record:
            problem = _text_problem(field, record[field])
            if problem is not None:
                yield problem


def _version_problem(value: object) -> str | None:
    if isinstance(value, int) and not isinstance(value, bool) and value == REGISTER_VERSION:
        return None
    return f"'version' must be {REGISTER_VERSION}, not {value!r}"


def _source(source_id: str, record: Mapping) -> Source:
    fields = {field: record.get(field) for field in FIELDS}
    fields["licence_read_on"] = _iso_date(fields["licence_read_on"])
    return Source(id=source_id, **fields)


def parse_register(data: object) -> Register:
    """Validate an already-loaded register. Raises ``RegisterError`` listing every problem."""
    if not isinstance(data, Mapping):
        raise RegisterError(["the file must be a mapping with 'version' and 'sources'"])

    problems = [f"unknown top-level field {key!r}" for key in data if key not in TOP_LEVEL_FIELDS]
    if problem := _version_problem(data.get("version")):
        problems.append(problem)

    records = data.get("sources")
    if not isinstance(records, Mapping):
        problems.append("'sources' must be a mapping from source id to record")
        records = {}
    elif not records:
        problems.append("'sources' is empty: register at least one source")

    sources = {}
    for source_id, record in records.items():
        found = [f"sources.{source_id}: {p}" for p in _record_problems(source_id, record)]
        if found:
            problems.extend(found)
        else:
            sources[source_id] = _source(source_id, record)

    if problems:
        raise RegisterError(problems)
    return Register(sources=sources)


def load_register(path: Path) -> Register:
    """Read and validate the register at ``path``, raising ``RegisterError`` if that fails."""
    if not path.is_file():
        raise RegisterError([f"not found at {path}"])
    try:
        documents = [document for _, document in read_documents(path) if document is not None]
        if len(documents) != 1:
            raise RegisterError(["it must hold exactly one YAML document"])
        return parse_register(documents[0])
    except DataFileError as error:
        raise RegisterError([str(error)]) from error
