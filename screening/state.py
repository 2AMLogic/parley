"""The private review record: what a screen found in one session, and what a reviewer decided.

The record is kept in a file beside the session's private originals and never enters a release. It
holds where each flag sits, not what it matched: a digest of each text field, and character offsets.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sources.datafiles import DataFileError, read_documents

STATE_VERSION = 2
FIELDS = ("transcript", "translation")
CLEARED = "cleared"
MASKED = "masked"
DROPPED = "dropped"
EXCLUDED = "excluded"
DISPOSITIONS = (CLEARED, MASKED, DROPPED, EXCLUDED)
NO_PICKUP = "none"
OFFSET = "offset"
INTERVAL = "interval"
PARTNER_MODES = (NO_PICKUP, OFFSET, INTERVAL)
REVIEWER_CODE = re.compile(r"^R[0-9]{4}$")
FLAG_ID = re.compile(r"^(SE[0-9]{4})/(SG[0-9]{4})/(transcript|translation)#([0-9]+)$")


class StateError(ValueError):
    """A review record cannot be read or does not follow its format."""


def now() -> str:
    """This moment in UTC, as the records write a time."""
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def digest(text: str) -> str:
    """A short fixed name for ``text``, to tell whether it changed since it was screened."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def flag_id(session: str, segment: str, field_name: str, index: int) -> str:
    return f"{session}/{segment}/{field_name}#{index}"


def parse_flag_id(value: str) -> tuple[str, str, str, int]:
    """``(session, segment, field, index)`` of a flag id. ``ValueError`` when it is not one."""
    found = FLAG_ID.match(value)
    if not found:
        raise ValueError(f"{value!r} is not a flag id; write one as SE0001/SG0001/transcript#0")
    return found[1], found[2], found[3], int(found[4])


@dataclass
class Partner:
    """What is known about a segment's speech on the other track of its session.

    Each track has its own time, so a mask or a drop on one track says nothing about where the same
    speech sits on the other. ``mode`` is ``none`` when the other track cannot hold it, ``offset``
    when it sits ``offset`` seconds later than on its own track, and ``interval`` when a reviewer
    verified ``start`` and ``end`` on the other track.
    """

    mode: str
    by: str = ""
    at: str = ""
    offset: float = 0.0
    start: float = 0.0
    end: float = 0.0

    def span(self, start: float, end: float) -> tuple[float, float] | None:
        """The span on the other track for a segment at ``[start, end)`` on its own, or ``None``."""
        if self.mode == NO_PICKUP:
            return None
        if self.mode == OFFSET:
            return start + self.offset, end + self.offset
        return self.start, self.end


@dataclass
class Flag:
    """One match in one text field of one segment, and the reviewer's disposition of it."""

    id: str
    segment: str
    field: str
    start: int
    end: int
    category: str
    disposition: str | None = None
    by: str | None = None
    at: str | None = None


@dataclass(frozen=True)
class Exclusion:
    """A reviewer's decision to withhold this recording, independent of any text match."""

    by: str | None
    at: str | None


@dataclass
class SessionState:
    """The review record of one session."""

    session: str
    screened_at: str
    fields: dict[str, dict[str, str]] = field(default_factory=dict)
    flags: list[Flag] = field(default_factory=list)
    fill: str | None = None
    fill_problem: str | None = None
    partners: dict[str, Partner] = field(default_factory=dict)
    exclusion: Exclusion | None = None

    def flags_of(self, segment: str, field_name: str | None = None) -> list[Flag]:
        """The flags of one segment, or of one text field of it, in text order."""
        return [
            flag
            for flag in self.flags
            if flag.segment == segment and field_name in (None, flag.field)
        ]

    @property
    def excluded(self) -> Exclusion | None:
        """The recording-level decision, including one made on a flag in a legacy record."""
        if self.exclusion is not None:
            return self.exclusion
        return next((Exclusion(f.by, f.at) for f in self.flags if f.disposition == EXCLUDED), None)

    def dropped(self) -> set[str]:
        """The segments a reviewer dropped."""
        return {flag.segment for flag in self.flags if flag.disposition == DROPPED}

    def masked(self, segment: str, field_name: str) -> list[Flag]:
        """The flags of one text field of one segment that a reviewer masked."""
        return [flag for flag in self.flags_of(segment, field_name) if flag.disposition == MASKED]

    def unresolved(self, interval_errors: dict[str, str] | None = None) -> list[tuple[Flag, str]]:
        """Every flag that keeps the session from a release, with the reason it is unresolved.

        A flag on a dropped segment, or in an excluded session, needs nothing more: its speech and
        text go either way. A mask or a drop needs the segment's ``Partner``: without it the speech
        may remain on the other track.
        """
        if self.excluded:
            return []
        dropped = self.dropped()
        problems = []
        for flag in self.flags:
            if flag.segment in dropped and flag.disposition != DROPPED:
                continue
            if flag.disposition is None:
                problems.append((flag, f"open flag ({flag.category})"))
            elif flag.disposition in (MASKED, DROPPED):
                partner = self.partners.get(flag.segment)
                if partner is None:
                    reason = (
                        f"{flag.disposition}, but where the speech sits on the other track "
                        "is unknown"
                    )
                elif interval_errors is None and partner.mode != NO_PICKUP:
                    reason = "the interval has not been verified against the recording"
                else:
                    reason = (interval_errors or {}).get(flag.segment)
                if reason:
                    problems.append((flag, reason))
        return problems


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StateError(f"{label}: {value!r} is not a number")
    return float(value)


def _flag(item: Any, session: str) -> Flag:
    if not isinstance(item, dict):
        raise StateError(f"{session}: a flag is not an object")
    try:
        found = Flag(
            id=item["id"],
            segment=item["segment"],
            field=item["field"],
            start=int(item["start"]),
            end=int(item["end"]),
            category=item["category"],
            disposition=item.get("disposition"),
            by=item.get("by"),
            at=item.get("at"),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise StateError(f"{session}: a flag is malformed: {error}") from error
    try:
        who = parse_flag_id(found.id)
    except ValueError as error:
        raise StateError(f"{session}: {error}") from error
    if who[:3] != (session, found.segment, found.field) or found.field not in FIELDS:
        raise StateError(f"{found.id}: does not name the segment and field of its record")
    if found.disposition is not None and found.disposition not in DISPOSITIONS:
        raise StateError(f"{found.id}: {found.disposition!r} is not a disposition")
    return found


def _partner(data: Any, label: str) -> Partner:
    if not isinstance(data, dict) or data.get("mode") not in PARTNER_MODES:
        raise StateError(f"{label}: mode must be one of {', '.join(PARTNER_MODES)}")
    return Partner(
        mode=data["mode"],
        by=str(data.get("by", "")),
        at=str(data.get("at", "")),
        offset=_number(data.get("offset", 0.0), f"{label}: offset"),
        start=_number(data.get("start", 0.0), f"{label}: start"),
        end=_number(data.get("end", 0.0), f"{label}: end"),
    )


def from_json(data: Any, session: str) -> SessionState:
    """The record in ``data``, which must be a supported record of ``session``."""
    if (
        not isinstance(data, dict)
        or data.get("version") not in (1, STATE_VERSION)
        or data.get("session") != session
    ):
        raise StateError(f"{session}: unsupported version or wrong session in review record")
    try:
        fields = {}
        for segment, by_field in data["fields"].items():
            fields[segment] = {}
            for field_name, value in by_field.items():
                if field_name not in FIELDS or not isinstance(value, str):
                    raise StateError(
                        f"{session}/{segment}.{field_name}: not the digest of a text field"
                    )
                fields[segment][field_name] = value
        exclusion = data["exclusion"] if data["version"] == STATE_VERSION else None
        state = SessionState(
            exclusion=Exclusion(**exclusion) if exclusion is not None else None,
            session=session,
            screened_at=str(data["screened_at"]),
            fields=fields,
            flags=[_flag(item, session) for item in data["flags"]],
            fill=data.get("fill"),
            fill_problem=data.get("fill_problem"),
            partners={
                segment: _partner(value, f"{session}/{segment}")
                for segment, value in data["partners"].items()
            },
        )
    except (KeyError, TypeError, AttributeError) as error:
        if isinstance(error, StateError):
            raise
        raise StateError(f"{session}: malformed review record: {error}") from error
    if state.fill is not None and not isinstance(state.fill, str):
        raise StateError(f"{session}: fill is not a digest")
    state.exclusion = state.excluded
    return state


def to_json(state: SessionState) -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "session": state.session,
        "screened_at": state.screened_at,
        "exclusion": asdict(state.excluded) if state.excluded else None,
        "fill": state.fill,
        "fill_problem": state.fill_problem,
        "fields": {segment: dict(by_field) for segment, by_field in sorted(state.fields.items())},
        "flags": [
            {
                "id": flag.id,
                "segment": flag.segment,
                "field": flag.field,
                "start": flag.start,
                "end": flag.end,
                "category": flag.category,
                "disposition": flag.disposition,
                "by": flag.by,
                "at": flag.at,
            }
            for flag in state.flags
        ],
        "partners": {
            segment: {
                "mode": partner.mode,
                "by": partner.by,
                "at": partner.at,
                "offset": partner.offset,
                "start": partner.start,
                "end": partner.end,
            }
            for segment, partner in sorted(state.partners.items())
        },
    }


def state_path(state_dir: Path, session: str) -> Path:
    return Path(state_dir) / f"{session}.json"


def load_state(path: Path) -> SessionState:
    """The record in ``path``, a file named after the session it belongs to."""
    path = Path(path)
    try:
        documents = read_documents(path)
    except DataFileError as error:
        raise StateError(f"{path.name}: {error}") from error
    if not documents:
        raise StateError(f"{path.name}: holds no record")
    return from_json(documents[0][1], path.stem)


def save_state(state: SessionState, path: Path) -> Path:
    """Write ``state`` to ``path`` as JSON, creating its directory."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(to_json(state), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return path
