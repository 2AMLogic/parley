"""Assemble the private originals of a release from what the export Worker serves.

The originals are what screening reads (``docs/screening.md``): a release directory with the
segments a release may hold, and their audio. Filtering happens here, before screening, because
the release check fails when a session of the originals is missing from the candidate or differs
from it.

A segment is kept only when it is complete and both its texts were reviewed. Everything else is left
out, and its speech is silenced on its own track and where it may have reached the other track, so
nothing nobody screened is published. Nothing is cut, so every time and offset stays what it was.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import re
import shutil
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import soundfile as sf

from screening.audio import sample_span
from screening.patterns import allowed_names

LICENCE = "CC-BY-4.0"
PICKUP = 0.5  # the longest delay at which ingest looks for a partner's voice
MINIMUM_RATE = 16000
OTHER_LANGUAGE = {"en": "es", "es": "en"}

INCOMPLETE = "incomplete"
NO_SPEECH = "no_speech"
STALE = "stale"
UNREVIEWED = "unreviewed"
OVERLAPPED = "overlapped"
RULES = (INCOMPLETE, NO_SPEECH, STALE, UNREVIEWED, OVERLAPPED)
WORDING = {
    INCOMPLETE: "incomplete",
    NO_SPEECH: "no speech",
    STALE: "stale translation",
    UNREVIEWED: "unreviewed",
    OVERLAPPED: "overlapped",
}

Span = tuple[float, float]
Place = tuple[str, float, float]
Track = tuple[np.ndarray, int]


class Refused(ValueError):
    """The command was asked to write where it will not, such as a directory that is not empty."""


class Source(Protocol):
    """What the export Worker serves: the index, a session, and one track's normalised audio."""

    def index(self) -> dict[str, Any]: ...
    def session(self, sid: str) -> dict[str, Any] | None: ...
    def audio(self, sid: str, track: str) -> bytes | None: ...


@dataclass(frozen=True)
class Release:
    """The name, version and date a manifest carries, each as the dataset format writes it."""

    name: str
    version: str
    date: str

    def __post_init__(self) -> None:
        shapes = {
            "name": r"[a-z0-9]+(-[a-z0-9]+)*",
            "version": r"[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?",
            "date": r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
        }
        for what, shape in shapes.items():
            value = getattr(self, what)
            if not isinstance(value, str) or not re.fullmatch(shape, value):
                raise ValueError(
                    f"the release {what} is {value!r}, which the dataset format refuses"
                )
        try:
            dt.date.fromisoformat(self.date)
        except ValueError as error:
            raise ValueError(f"the release date is {self.date!r}, which is not a day") from error


def rule(segment: Mapping[str, Any]) -> str | None:
    """Why ``segment`` is left out, or ``None`` when a release may hold it."""
    if segment["completed_at"] is None:
        return INCOMPLETE
    if segment["no_speech"]:
        return NO_SPEECH
    if segment["translation_stale"]:
        return STALE
    texts = (segment.get("transcript"), segment.get("translation"))
    if any(
        not isinstance(text, dict) or (text.get("review") or {}).get("status") != "reviewed"
        for text in texts
    ):
        return UNREVIEWED
    return None


def reached(segment: Mapping[str, Any], offsets: Mapping[str, float]) -> list[Place]:
    """Where the speech of ``segment`` may be audible: its own interval, and the other track's copy.

    A moment of a track is at ``offset + time`` on the session clock, so the same moment sits
    ``own offset - other offset`` away on the other track. A voice reaches the other microphone only
    after crossing the call, so that window is widened by ``PICKUP`` on each side.
    """
    own = segment["track"]
    other = next(track for track in offsets if track != own)
    start, end = segment["start"], segment["end"]
    shift = offsets[own] - offsets[other]
    return [(own, start, end), (other, start + shift - PICKUP, end + shift + PICKUP)]


@dataclass
class Selection:
    """The segments a session keeps, and the rule that left each of the others out."""

    kept: list[dict] = field(default_factory=list)
    left_out: list[dict] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)

    def counts(self) -> dict[str, int]:
        """How many segments each rule removed."""
        found = Counter(self.reasons.values())
        return {name: found[name] for name in RULES}

    def spans(self, offsets: Mapping[str, float]) -> dict[str, list[Span]]:
        """The spans to silence on each track, so that no left-out speech stays audible."""
        spans: dict[str, list[Span]] = {track: [] for track in offsets}
        for segment in self.left_out:
            for track, start, end in reached(segment, offsets):
                spans[track].append((start, end))
        return spans


def select(segments: Sequence[Mapping[str, Any]], offsets: Mapping[str, float]) -> Selection:
    """Which segments of a session a release holds, and which rule left each of the others out.

    A kept segment that a silenced window touches is left out too, and its windows then reach
    further segments, until nothing changes. Otherwise its text would describe silenced audio, or
    speech nobody screened would stay audible beside it.
    """
    selection = Selection()
    queue: deque[Mapping[str, Any]] = deque()
    for segment in sorted(segments, key=lambda segment: segment["id"]):
        why = rule(segment)
        if why is None:
            selection.kept.append(segment)
        else:
            selection.left_out.append(segment)
            selection.reasons[segment["id"]] = why
            queue.append(segment)
    while queue:
        for track, start, end in reached(queue.popleft(), offsets):
            for segment in selection.kept[:]:
                if (
                    segment["track"] == track
                    and segment["start"] <= end
                    and segment["end"] >= start
                ):
                    selection.kept.remove(segment)
                    selection.left_out.append(segment)
                    selection.reasons[segment["id"]] = OVERLAPPED
                    queue.append(segment)
    return selection


def silence(samples: np.ndarray, rate: int, spans: Iterable[Span]) -> np.ndarray:
    """A copy of ``samples`` with every span, clipped to the track, set to zero."""
    silenced = samples.copy()
    for start, end in spans:
        first, last = sample_span(start, end, rate)
        # Both ends are clamped: a negative slice end would count back from the end of the track.
        silenced[max(first, 0) : max(last, 0)] = 0
    return silenced


def encode(samples: np.ndarray, rate: int) -> bytes:
    """``samples`` as a 16-bit FLAC file."""
    buffer = io.BytesIO()
    sf.write(buffer, samples, rate, format="FLAC", subtype="PCM_16")
    return buffer.getvalue()


def decode(data: bytes, track: str) -> Track:
    """The mono 16-bit samples of the normalised FLAC track ``data`` holds, and its rate."""
    try:
        info = sf.info(io.BytesIO(data))
        samples, rate = sf.read(io.BytesIO(data), dtype="int16")
    except sf.LibsndfileError as error:
        raise ValueError(f"{track}: cannot be read") from error
    if (
        info.format != "FLAC"
        or info.subtype != "PCM_16"
        or info.channels != 1
        or info.samplerate < MINIMUM_RATE
    ):
        raise ValueError(f"{track}: not a mono 16-bit FLAC track at {MINIMUM_RATE} Hz or more")
    return samples, rate


def seconds(frames: int, rate: int) -> float:
    """The length of ``frames`` samples, in whole milliseconds so no time points past the audio."""
    return (frames * 1000 // rate) / 1000


def offsets(tracks: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    return {track["id"]: track["offset"] for track in tracks}


@dataclass
class Session:
    """One session of the originals, with its speaker records and its card fill."""

    record: dict[str, Any]
    speakers: list[dict]
    fill: dict[str, Any]
    audio: dict[str, bytes]
    selection: Selection


@dataclass
class LeftOut:
    """A session the originals do not hold, and why."""

    session: str
    reason: str


def missing(detail: Mapping[str, Any]) -> str | None:
    """Why nothing can be assembled from what the export serves for a session, or ``None``."""
    tracks = detail["tracks"]
    speakers = (detail["speaker_a"], detail["speaker_b"])
    if detail["card"] is None:
        return "no room"
    if not isinstance(detail["card_fill"], dict):
        return "no card fill"
    if detail["clock_zero"] is None:
        return "no clock zero"
    if (
        len(tracks) != 2
        or len({track["id"] for track in tracks}) != 2
        or sorted(track["speaker"] for track in tracks) != sorted(speakers)
    ):
        return "no stored track for each speaker"
    for track in sorted(tracks, key=lambda track: track["id"]):
        if track["offset"] is None:
            return f"{track['id']} has no offset"
        if not track["device_class"] or not track["room_noise"]:
            return f"{track['id']} has no recording conditions"
    if not detail["segments"]:
        return "no segments"
    stored = {track["id"] for track in tracks}
    for segment in sorted(detail["segments"], key=lambda segment: segment["id"]):
        if segment["track"] not in stored:
            return (
                f"{segment['id']} is on track {segment['track']}, which the recorder did not store"
            )
    if not select(detail["segments"], offsets(tracks)).kept:
        return "no segment is kept"
    return None


def fill_problem(detail: Mapping[str, Any]) -> str | None:
    """Why the session's card fill is not one ``screening`` reads, or ``None``."""
    fill = detail["card_fill"]
    if fill.get("card") != detail["card"]:
        return f"the card fill is not a fill of card {detail['card']}"
    try:
        allowed_names(fill)
    except (AttributeError, KeyError, TypeError, ValueError):
        return "the card fill is not a filled card record"
    return None


def text(stored: Mapping[str, Any]) -> dict[str, Any]:
    return {"text": stored["text"], "provenance": stored["provenance"], "review": stored["review"]}


def record(
    detail: Mapping[str, Any],
    tracks: Sequence[Mapping[str, Any]],
    selection: Selection,
    decoded: Mapping[str, Track],
) -> dict[str, Any]:
    """The session record of the dataset format, with only the segments ``selection`` keeps."""
    sid = detail["id"]
    codes = (detail["speaker_a"], detail["speaker_b"])
    day = dt.datetime.fromtimestamp(detail["clock_zero"] / 1000, dt.timezone.utc)
    released = []
    for track in tracks:
        samples, rate = decoded[track["id"]]
        released.append(
            {
                "id": track["id"],
                "speaker": track["speaker"],
                "audio": f"audio/{sid}/{track['id']}.flac",
                "codec": "flac",
                "sample_rate": rate,
                "channels": 1,
                "duration": seconds(samples.size, rate),
                "recording": {
                    "device_class": track["device_class"],
                    "room_noise": track["room_noise"],
                },
                "provenance": [f"human:{track['speaker']}"],
            }
        )
    speaker_of = {track["id"]: track["speaker"] for track in tracks}
    return {
        "schema_version": 1,
        "id": sid,
        "scenario_id": detail["card"],
        "date": day.date().isoformat(),
        "split": detail["split"],
        "speakers": [{"code": code, "split": detail["split"]} for code in codes],
        "tracks": released,
        "segments": [
            {
                "id": segment["id"],
                "track": segment["track"],
                "speaker": speaker_of[segment["track"]],
                "language": segment["language"],
                "start": float(segment["start"]),
                "end": float(segment["end"]),
                "transcript": text(segment["transcript"]),
                "translation": {
                    "language": OTHER_LANGUAGE[segment["language"]],
                    **text(segment["translation"]),
                },
            }
            for segment in selection.kept
        ],
        "licence": LICENCE,
        "provenance": [f"human:{code}" for code in codes],
    }


def build(
    detail: Mapping[str, Any],
    speakers: Mapping[str, Mapping[str, Any]],
    load: Callable[[str], bytes | None],
) -> Session | LeftOut:
    """The session of ``detail``, with each track read through ``load``, or why it is left out.

    ``speakers`` holds the speaker records the export serves, by code. Nothing is written here.
    """
    sid = detail["id"]
    if reason := missing(detail):
        return LeftOut(sid, reason)
    if reason := fill_problem(detail):
        return LeftOut(sid, reason)
    records = []
    for code in (detail["speaker_a"], detail["speaker_b"]):
        if code not in speakers:
            return LeftOut(sid, f"no speaker record for {code}")
        records.append(speakers[code])
    tracks = sorted(detail["tracks"], key=lambda track: track["id"])
    decoded: dict[str, Track] = {}
    for track in tracks:
        data = load(track["id"])
        if data is None:
            return LeftOut(sid, f"{track['id']} has no normalised track in storage")
        try:
            decoded[track["id"]] = decode(data, track["id"])
        except ValueError as error:
            return LeftOut(sid, str(error))
    selection = select(detail["segments"], offsets(tracks))
    for segment in selection.kept:
        samples, rate = decoded[segment["track"]]
        if not 0 <= segment["start"] < segment["end"] <= seconds(samples.size, rate):
            return LeftOut(sid, f"{segment['id']} is not inside track {segment['track']}")
    spans = selection.spans(offsets(tracks))
    audio = {}
    for track in tracks:
        samples, rate = decoded[track["id"]]
        audio[track["id"]] = encode(silence(samples, rate, spans[track["id"]]), rate)
    return Session(
        record=record(detail, tracks, selection, decoded),
        speakers=records,
        fill=detail["card_fill"],
        audio=audio,
        selection=selection,
    )


def line(outcome: Session | LeftOut) -> str:
    """One line of the report.

    A session left out and why, or what was kept of a session and what each rule took out.
    """
    if isinstance(outcome, LeftOut):
        return f"{outcome.session}: left out: {outcome.reason}"
    counts = outcome.selection.counts()
    removed = ", ".join(f"{counts[name]} {WORDING[name]}" for name in RULES)
    kept, left_out = len(outcome.selection.kept), len(outcome.selection.left_out)
    return (
        f"{outcome.record['id']}: written with {kept} of {kept + left_out} segments; "
        f"left out: {removed}"
    )


@dataclass
class Report:
    """What a run assembled, in the order the export listed the sessions."""

    outcomes: list[Session | LeftOut] = field(default_factory=list)

    @property
    def written(self) -> list[Session]:
        return [outcome for outcome in self.outcomes if isinstance(outcome, Session)]

    @property
    def left_out(self) -> list[LeftOut]:
        return [outcome for outcome in self.outcomes if isinstance(outcome, LeftOut)]


def collect(source: Source) -> Report:
    """Assemble every session the export offers, reading each through ``source``.

    A session the Worker no longer serves, because a speaker withdrew since the list was read, is
    left out.
    """
    index = source.index()
    speakers = {speaker["code"]: speaker for speaker in index["speakers"]}
    report = Report()
    for offered in index["sessions"]:
        sid = offered["id"]
        detail = source.session(sid)
        if detail is None:
            report.outcomes.append(LeftOut(sid, "no longer exportable"))
        else:
            report.outcomes.append(
                build(detail, speakers, lambda track, sid=sid: source.audio(sid, track))
            )
    return report


def _require_empty(directory: Path, staging: Path | None = None) -> None:
    if directory.exists() and (
        not directory.is_dir() or any(entry != staging for entry in directory.iterdir())
    ):
        raise Refused(f"{directory} already holds something; name a new or empty directory")


def check_directories(out: Path, fills: Path) -> None:
    """Refuse to write into a directory that holds something, or the fills inside the originals.

    Originals are never changed once screened, and a fill belongs to the session it screened: it is
    input to screening, not a release file, so it never goes inside the originals.
    """
    out, fills = Path(out), Path(fills)
    for directory in (out, fills):
        _require_empty(directory)
    for inner, outer in ((fills, out), (out, fills)):
        if inner.resolve().is_relative_to(outer.resolve()):
            raise Refused(f"{inner} is inside {outer}; the fills go outside the originals")


def _write_json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


@contextmanager
def _reserve(directory: Path) -> Iterator[Path]:
    """Reserve a destination and stage inside it so new entries inherit its access policy."""
    directory.mkdir(parents=True, exist_ok=True)
    # An exclusive mkdir claims this destination. payout.js checks this marker too.
    staging = directory / ".parley-assembling"
    try:
        staging.mkdir(mode=0o700)
    except FileExistsError as error:
        raise Refused(f"{directory} is reserved; name a new or empty directory") from error
    try:
        _require_empty(directory, staging)
        yield staging
    finally:
        shutil.rmtree(staging)


def write(report: Report, out: Path, fills: Path, release: Release) -> Path:
    """Write ``report`` into the originals at ``out`` and the fills of its sessions into ``fills``.

    Both directories must be new or empty, and neither inside the other (``check_directories``).
    Both are reserved while writing. The manifest appears only after the matching originals
    and fills are in place. Returns its path.
    """
    out, fills = Path(out), Path(fills)
    check_directories(out, fills)
    with _reserve(out.resolve()) as originals, _reserve(fills.resolve()) as saved_fills:
        _write_originals(report, originals, saved_fills, release)
        for stage in (originals, saved_fills):
            _require_empty(stage.parent, stage)

        # Keep both reservations until publication or rollback is complete.
        with ExitStack() as rollback:
            for stage in (saved_fills, originals):
                entries = sorted(stage.iterdir(), key=lambda path: path.name == "manifest.json")
                for source in entries:
                    target = stage.parent / source.name
                    source.rename(target)
                    rollback.callback(target.rename, source)
            rollback.pop_all()
    return out / "manifest.json"


def _write_originals(report: Report, out: Path, fills: Path, release: Release) -> None:
    items = []
    speakers: dict[str, dict] = {}
    for session in report.written:
        record_ = session.record
        sid = record_["id"]
        _write_json(out / "sessions" / f"{sid}.json", record_)
        _write_json(fills / f"{sid}.json", session.fill)
        for track in record_["tracks"]:
            path = out / track["audio"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(session.audio[track["id"]])
        items.append(
            {
                "id": sid,
                "path": f"sessions/{sid}.json",
                "split": record_["split"],
                "licence": record_["licence"],
                "provenance": record_["provenance"],
            }
        )
        speakers.update({speaker["code"]: speaker for speaker in session.speakers})
    for code in sorted(speakers):
        _write_json(out / "speakers" / f"{code}.json", speakers[code])
    _write_json(
        out / "manifest.json",
        {
            "schema_version": 1,
            "name": release.name,
            "version": release.version,
            "date": release.date,
            "licence": LICENCE,
            "items": items,
        },
    )
