"""The private review record: what a screen found in one session, and what a reviewer decided.

The record is kept in a file beside the session's private originals and never enters a release. It
holds where each flag sits, not what it matched: a digest of each text field, and character offsets.
It also holds the track and interval each segment had when it was screened, so a mask or a drop
stays tied to the speech the reviewer decided on when the record is edited afterwards.

A flag's id is given once. When a field is screened afresh its matches get ids no earlier flag of
that field had, so a decision made from an old listing never lands on a match nobody looked at.
Every command that changes a record holds the session's lock from reading it to replacing it, and
the file is replaced in one step, so two commands at once cannot lose each other's decisions.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sources.datafiles import DataFileError, read_documents

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows has no fcntl
    fcntl = None
    import msvcrt

STATE_VERSION = 5
LOCK_WAIT = 30.0
LOCK_POLL = 0.05
FIELDS = ("transcript", "translation")
CLEARED = "cleared"
MASKED = "masked"
DROPPED = "dropped"
EXCLUDED = "excluded"
DISPOSITIONS = (CLEARED, MASKED, DROPPED, EXCLUDED)
HOLD_DISPOSITIONS = (CLEARED, MASKED, EXCLUDED)
NO_PICKUP = "none"
OFFSET = "offset"
INTERVAL = "interval"
PARTNER_MODES = (NO_PICKUP, OFFSET, INTERVAL)
REVIEWER_CODE = re.compile(r"^R[0-9]{4}$")
FLAG_ID = re.compile(r"^(SE[0-9]{4})/(SG[0-9]{4})/(transcript|translation)#m?([0-9]+)$")
HOLD_ID = re.compile(r"^(SE[0-9]{4})/(SG[0-9]{4})/audio#([0-9]+)$")


class StateError(ValueError):
    """A review record cannot be read or does not follow its format."""


class StateBusy(StateError):
    """Another command held a session's lock for as long as this one was willing to wait."""


def now() -> str:
    """This moment in UTC, as the records write a time."""
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def digest(text: str) -> str:
    """A short fixed name for ``text``, to tell whether it changed since it was screened."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def flag_id(session: str, segment: str, field_name: str, index: int, prefix: str = "") -> str:
    """The id of the flag that was given ``index`` among those of one text field of a segment."""
    return f"{session}/{segment}/{field_name}#{prefix}{index}"


def parse_flag_id(value: str) -> tuple[str, str, str, int]:
    """``(session, segment, field, index)`` of a flag id. ``ValueError`` when it is not one."""
    found = FLAG_ID.match(value)
    if not found:
        raise ValueError(f"{value!r} is not a flag id; write one as SE0001/SG0001/transcript#0")
    return found[1], found[2], found[3], int(found[4])


def hold_id(session: str, segment: str, index: int) -> str:
    return f"{session}/{segment}/audio#{index}"


def parse_hold_id(value: str) -> tuple[str, str, int]:
    """``(session, segment, index)`` of a held decision's id. ``ValueError`` when it is not one."""
    found = HOLD_ID.match(value)
    if not found:
        raise ValueError(f"{value!r} is not a held decision; write one as SE0001/SG0001/audio#0")
    return found[1], found[2], int(found[3])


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
class Place:
    """Where a segment's speech sat when it was screened: its track, and its interval on it."""

    track: str
    start: float
    end: float

    def contains(self, other: Place) -> bool:
        """Whether ``other`` lies on the same track and wholly inside this interval."""
        return self.track == other.track and self.start <= other.start and other.end <= self.end

    def __str__(self) -> str:
        return f"{self.track} {self.start}–{self.end}"


@dataclass
class Hold:
    """A mask or a drop that an edit to the record took away from its segment.

    The reviewer decided on speech at ``place``. Then the segment was removed, moved, or its text
    was screened afresh, and the recording still holds that speech. The decision waits here until
    a reviewer settles it: ``masked`` silences ``place`` and its span on the other track, and
    ``cleared`` withdraws it. ``place`` is ``None`` when the record that held the decision kept no
    intervals.
    """

    id: str
    segment: str
    decision: str
    place: Place | None
    partner: Partner | None = None
    disposition: str | None = None
    by: str | None = None
    at: str | None = None

    def __str__(self) -> str:
        what = "drop" if self.decision == DROPPED else "mask"
        return f"a {what} of {self.place}" if self.place else f"a {what} with no recorded interval"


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
    places: dict[str, Place] = field(default_factory=dict)
    holds: list[Hold] = field(default_factory=list)
    issued: dict[str, dict[str, int]] = field(default_factory=dict)
    id_prefix: str = ""

    def __post_init__(self) -> None:
        """Count every flag the record holds among the ids its field has given out."""
        for flag in self.flags:
            by_field = self.issued.setdefault(flag.segment, {})
            index = parse_flag_id(flag.id)[3]
            by_field[flag.field] = max(by_field.get(flag.field, 0), index + 1)

    def next_index(self, segment: str, field_name: str) -> int:
        """The index for a new flag of one text field: one no other match of it was ever given.

        ``issued`` counts the ids each field has given out and only grows, also across the screens
        that drop a field's flags or its segment. An id therefore names one match for good.
        """
        by_field = self.issued.setdefault(segment, {})
        index = by_field.get(field_name, 0)
        by_field[field_name] = index + 1
        return index

    def replaced(self, value: str) -> bool:
        """Whether ``value`` is the id of a flag this record gave out and no longer holds."""
        try:
            _, segment, field_name, index = parse_flag_id(value)
        except ValueError:
            return False
        return index < self.issued.get(segment, {}).get(field_name, 0) and all(
            flag.id != value for flag in self.flags
        )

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
        decided = [*self.flags, *self.holds]
        return next((Exclusion(d.by, d.at) for d in decided if d.disposition == EXCLUDED), None)

    def dropped(self) -> set[str]:
        """The segments a reviewer dropped."""
        return {flag.segment for flag in self.flags if flag.disposition == DROPPED}

    def masked(self, segment: str, field_name: str) -> list[Flag]:
        """The flags of one text field of one segment that a reviewer masked."""
        return [flag for flag in self.flags_of(segment, field_name) if flag.disposition == MASKED]

    def decision(self, segment: str) -> str | None:
        """What the flags of ``segment`` do to its speech: a drop, a mask, or nothing."""
        found = {flag.disposition for flag in self.flags_of(segment)}
        return DROPPED if DROPPED in found else MASKED if MASKED in found else None

    def moved(self, record: dict[str, Any]) -> dict[str, str]:
        """The segments that are not where this record screened them, each with what happened.

        A mask or a drop is placed by its segment's track and interval, so a segment that was
        removed, given another track or given other times since the screen needs another screen
        before anything is built from the record. A segment the screen never saw is not listed.
        """
        found = {}
        for segment in record["segments"]:
            sid = segment["id"]
            if sid not in self.fields:
                continue
            if sid not in self.places:
                found[sid] = "its track and interval were not recorded when it was screened"
            elif self.places[sid] != Place(segment["track"], segment["start"], segment["end"]):
                found[sid] = "moved since screening"
        present = {segment["id"] for segment in record["segments"]}
        for sid in sorted(self.fields.keys() - present):
            found[sid] = "removed since screening"
        return found

    def covered(self, hold: Hold) -> bool:
        """Whether a current decision covers the held speech on both tracks."""
        if hold.place is None:
            return False
        pickup = hold.partner.span(hold.place.start, hold.place.end) if hold.partner else None
        for segment, place in self.places.items():
            if not place.contains(hold.place) or self.decision(segment) is None:
                continue
            partner = self.partners.get(segment)
            if partner is None:
                continue
            if pickup is None:
                return True
            covered = partner.span(place.start, place.end)
            if covered is not None and covered[0] <= pickup[0] < pickup[1] <= covered[1]:
                return True
        return False

    def outstanding(self, interval_errors: dict[str, str] | None = None) -> list[tuple[Hold, str]]:
        """Every held decision that keeps the session from a release, with the reason.

        One that no reviewer settled blocks until a mask or a drop covers its speech again. One
        settled as a mask needs the other track and an interval that fits the recording, as a
        mask on a segment does.
        """
        if self.excluded:
            return []
        problems = []
        for hold in self.holds:
            reason = None
            if hold.place is None and hold.disposition in (None, MASKED):
                reason = f"{hold}: clear it after checking both tracks or exclude the recording"
            elif hold.disposition is None:
                if not self.covered(hold):
                    reason = (
                        f"{hold} is no longer carried by a flag; settle it as masked or cleared"
                    )
            elif hold.disposition == MASKED:
                if hold.partner is None:
                    reason = "masked, but where the speech sits on the other track is unknown"
                elif interval_errors is None and hold.partner.mode != NO_PICKUP:
                    reason = "the interval has not been verified against the recording"
                else:
                    reason = (interval_errors or {}).get(hold.id)
            if reason:
                problems.append((hold, reason))
        return problems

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


def _place(data: Any, label: str) -> Place:
    if not isinstance(data, dict) or not isinstance(data.get("track"), str):
        raise StateError(f"{label}: not a track and an interval")
    return Place(
        data["track"],
        _number(data.get("start"), f"{label}: start"),
        _number(data.get("end"), f"{label}: end"),
    )


def _hold(item: Any, session: str) -> Hold:
    if not isinstance(item, dict):
        raise StateError(f"{session}: a held decision is not an object")
    try:
        found = Hold(
            id=item["id"],
            segment=item["segment"],
            decision=item["decision"],
            place=None if item["place"] is None else _place(item["place"], str(item["id"])),
            partner=None if item["partner"] is None else _partner(item["partner"], str(item["id"])),
            disposition=item.get("disposition"),
            by=item.get("by"),
            at=item.get("at"),
        )
        who = parse_hold_id(found.id)
    except (KeyError, TypeError, ValueError) as error:
        if isinstance(error, StateError):
            raise
        raise StateError(f"{session}: a held decision is malformed: {error}") from error
    if who[:2] != (session, found.segment):
        raise StateError(f"{found.id}: does not name the segment of its record")
    if found.decision not in (MASKED, DROPPED):
        raise StateError(f"{found.id}: {found.decision!r} is not a mask or a drop")
    if found.disposition is not None and found.disposition not in HOLD_DISPOSITIONS:
        raise StateError(f"{found.id}: {found.disposition!r} does not settle a held decision")
    return found


def _issued(data: Any, session: str) -> dict[str, dict[str, int]]:
    if not isinstance(data, dict):
        raise StateError(f"{session}: issued is not a count of flag ids for each text field")
    issued: dict[str, dict[str, int]] = {}
    for segment, by_field in data.items():
        if not isinstance(by_field, dict):
            raise StateError(f"{session}/{segment}: issued is not a count for each text field")
        issued[segment] = {}
        for field_name, count in by_field.items():
            if (
                field_name not in FIELDS
                or isinstance(count, bool)
                or not isinstance(count, int)
                or count < 0
            ):
                raise StateError(
                    f"{session}/{segment}.{field_name}: issued is not a count of flag ids"
                )
            issued[segment][field_name] = count
    return issued


def from_json(data: Any, session: str) -> SessionState:
    """The record in ``data``, which must be a supported record of ``session``.

    A record older than version 3 kept no intervals: it reads with no places, so the release check
    asks for another screen of its session. Versions 1–3 did not count retired flag ids, and a
    version 4 record may have been upgraded with an incomplete count. Keep their surviving ids,
    but reserve a distinct prefix for all future matches, even after a save with no flags.
    """
    if (
        not isinstance(data, dict)
        or data.get("version") not in (1, 2, 3, 4, STATE_VERSION)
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
        exclusion = data["exclusion"] if data["version"] >= 2 else None
        placed = data["version"] >= 3
        state = SessionState(
            id_prefix=data["id_prefix"] if data["version"] >= 5 else "m",
            issued=_issued(data["issued"], session) if data["version"] >= 4 else {},
            places={
                segment: _place(value, f"{session}/{segment}")
                for segment, value in (data["places"].items() if placed else ())
            },
            holds=[_hold(item, session) for item in (data["holds"] if placed else ())],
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
    if state.id_prefix not in ("", "m"):
        raise StateError(f"{session}: unknown flag id prefix")
    if state.fill is not None and not isinstance(state.fill, str):
        raise StateError(f"{session}: fill is not a digest")
    if len({hold.id for hold in state.holds}) != len(state.holds):
        raise StateError(f"{session}: two held decisions share an id")
    if len({flag.id for flag in state.flags}) != len(state.flags):
        raise StateError(f"{session}: two flags share an id")
    state.exclusion = state.excluded
    return state


def _partner_json(partner: Partner) -> dict[str, Any]:
    return {
        "mode": partner.mode,
        "by": partner.by,
        "at": partner.at,
        "offset": partner.offset,
        "start": partner.start,
        "end": partner.end,
    }


def to_json(state: SessionState) -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "id_prefix": state.id_prefix,
        "session": state.session,
        "screened_at": state.screened_at,
        "exclusion": asdict(state.excluded) if state.excluded else None,
        "fill": state.fill,
        "fill_problem": state.fill_problem,
        "fields": {segment: dict(by_field) for segment, by_field in sorted(state.fields.items())},
        "issued": {segment: dict(by_field) for segment, by_field in sorted(state.issued.items())},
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
            segment: _partner_json(partner) for segment, partner in sorted(state.partners.items())
        },
        "places": {segment: asdict(place) for segment, place in sorted(state.places.items())},
        "holds": [
            {
                "id": hold.id,
                "segment": hold.segment,
                "decision": hold.decision,
                "place": asdict(hold.place) if hold.place else None,
                "partner": _partner_json(hold.partner) if hold.partner else None,
                "disposition": hold.disposition,
                "by": hold.by,
                "at": hold.at,
            }
            for hold in state.holds
        ],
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
    """Write ``state`` to ``path`` as JSON, creating its directory.

    The record is written beside ``path`` and put in its place in one step, so a reader finds the
    record as it was or as it is now, never part of one, and a write that fails leaves it as it
    was. A new record is owner-only. A record that exists keeps its permissions. To update it,
    hold ``locked(path)`` from reading it to saving it.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(to_json(state), indent=2, ensure_ascii=False) + "\n"
    descriptor, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        with contextlib.suppress(FileNotFoundError):
            os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
    return path


def lock_path(path: Path) -> Path:
    """The lock file of the review record at ``path``: ``SE0001.lock`` beside ``SE0001.json``."""
    return Path(path).with_suffix(".lock")


def _try_lock(descriptor: int) -> bool:
    """Take the lock if nobody holds it. Any other failure is the caller's to report."""
    try:
        if fcntl is not None:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:  # pragma: no cover - Windows
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    except (BlockingIOError, PermissionError):
        return False
    return True


def _unlock(descriptor: int) -> None:
    if fcntl is not None:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    else:  # pragma: no cover - Windows
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def locked(path: Path, wait: float | None = None) -> Iterator[None]:
    """Hold the lock of the review record at ``path`` for the length of the block.

    Whoever changes a record reads it, changes it and saves it under this lock, so the change is
    made to the record as it then is and no other command's change is lost between the read and
    the write. The lock is on a file of its own beside the record, which is left in place: the
    record itself is replaced on every save, and a lock on it would go with the old file. The
    system lets go of the lock when the command ends, however it ends.

    A second command waits for the first, up to ``wait`` seconds or else ``LOCK_WAIT``, then gives
    up with ``StateBusy`` and has changed nothing.
    """
    path = Path(path)
    lock = lock_path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(lock, os.O_RDWR | os.O_CREAT, 0o666)
    except OSError as error:
        raise StateError(f"{lock}: the lock cannot be opened: {error.strerror or error}") from error
    try:
        deadline = time.monotonic() + (LOCK_WAIT if wait is None else wait)
        try:
            while not _try_lock(descriptor):
                if time.monotonic() >= deadline:
                    raise StateBusy(
                        f"{path.stem}: another command is changing this review record; nothing "
                        "was changed here, so run the command again"
                    )
                time.sleep(LOCK_POLL)
        except OSError as error:
            raise StateError(
                f"{lock}: the lock cannot be taken: {error.strerror or error}"
            ) from error
        try:
            yield
        finally:
            _unlock(descriptor)
    finally:
        os.close(descriptor)
