"""Ingest one session: store and check its two uploaded tracks, segment them, save the result.

The input, the stored layout and every field of the result are described in ``docs/ingest.md``.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ingest import audio, quality, vad
from sources.datafiles import DataFileError, read_documents

VERSION = (
    1  # of the ingest result; it changes with the result's fields, the detector or a threshold
)
AUDIO = "audio"
RESULTS = "ingest"

# The identifiers, languages and licences of the dataset format (schema/common.schema.json).
SESSION_ID = re.compile(r"SE[0-9]{4}")
TRACK_ID = re.compile(r"T[0-9]{4}")
SPEAKER_CODE = re.compile(r"S[0-9]{4}")
LANGUAGES = ("en", "es")
LICENCES = ("CC-BY-4.0", "CC0-1.0", "Apache-2.0", "MIT", "BSD-2-Clause", "BSD-3-Clause")
MAX_SEGMENTS = 9999  # a segment id has four digits


class IngestError(Exception):
    """A session could not be ingested. The message names the file and what is wrong with it."""


@dataclass(frozen=True)
class Track:
    """One uploaded track, as the upload metadata describes it."""

    id: str
    speaker: str
    language: str
    source: Path
    container: str
    offset: float


@dataclass(frozen=True)
class Upload:
    session: str
    licence: str
    tracks: tuple[Track, Track]


def segment_id(number: int) -> str:
    return f"SG{number:04d}"


def _matches(pattern: re.Pattern[str]) -> Callable[[Any], bool]:
    return lambda value: isinstance(value, str) and pattern.fullmatch(value) is not None


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _below(value: Any) -> bool:
    """Whether ``value`` is a relative path that does not point upward."""
    return (
        isinstance(value, str)
        and value != ""
        and not (Path(value).is_absolute() or ".." in Path(value).parts)
    )


# For each field: whether a value is acceptable, and what an acceptable value is.
SESSION_FIELDS = {
    "session": (_matches(SESSION_ID), "a session id such as SE0001"),
    "licence": (lambda value: value in LICENCES, f"one of {', '.join(LICENCES)}"),
    "tracks": (lambda value: isinstance(value, list), "the session's two tracks"),
}
TRACK_FIELDS = {
    "id": (_matches(TRACK_ID), "a track id such as T0001"),
    "speaker": (_matches(SPEAKER_CODE), "a speaker code such as S0001"),
    "language": (lambda value: value in LANGUAGES, "the language spoken on the track, en or es"),
    "audio": (_below, "a path to the upload from the directory of the metadata"),
}
OPTIONAL_TRACK_FIELDS = {"offset": (_number, "a number of seconds")}


def _problems(record: Any, where: str, required: dict, optional: dict | None = None) -> list[str]:
    """What keeps ``record`` from having exactly the ``required`` and ``optional`` fields."""
    if not isinstance(record, dict):
        return [f"{where}: must be an object"]
    fields = {**required, **(optional or {})}
    problems = [
        f"{where}.{name}: not a field of the upload metadata"
        for name in record.keys() - fields.keys()
    ]
    for name, (accepts, expected) in fields.items():
        if name not in record:
            if name in required:
                problems.append(f"{where}.{name}: missing; it must be {expected}")
        elif not accepts(record[name]):
            problems.append(f"{where}.{name}: {record[name]!r} is not {expected}")
    return sorted(problems)


def read_upload(path: Path) -> Upload:
    """The upload ``path`` describes, once its fields are valid and both its files decode."""
    try:
        documents = read_documents(path)
    except DataFileError as error:
        raise IngestError(f"{path}: {error}") from error
    document = documents[0][1] if len(documents) == 1 else None

    problems = _problems(document, "$", SESSION_FIELDS)
    entries = document.get("tracks") if isinstance(document, dict) else None
    if isinstance(entries, list):
        for index, entry in enumerate(entries):
            problems += _problems(entry, f"$.tracks[{index}]", TRACK_FIELDS, OPTIONAL_TRACK_FIELDS)
        if len(entries) != 2:
            problems.append("$.tracks: must hold exactly two tracks, one per speaker")
    if not problems:
        for name in ("id", "speaker"):
            if entries[0][name] == entries[1][name]:
                problems.append(f"$.tracks: both tracks have the {name} {entries[0][name]!r}")
    if problems:
        raise IngestError("\n".join(f"{path}: {problem}" for problem in problems))

    tracks = []
    for index, entry in enumerate(entries):
        source = path.parent / entry["audio"]
        if not source.is_file():
            raise IngestError(f"{path}: $.tracks[{index}].audio: {entry['audio']}: not found")
        if any(source.samefile(track.source) for track in tracks):
            raise IngestError(f"{path}: $.tracks: both tracks have the audio {str(source)!r}")
        try:
            container = audio.probe(source)
        except audio.AudioError as error:
            raise IngestError(f"{path}: $.tracks[{index}].audio: {error}") from error
        tracks.append(
            Track(
                id=entry["id"],
                speaker=entry["speaker"],
                language=entry["language"],
                source=source,
                container=container,
                offset=float(entry.get("offset", 0.0)),
            )
        )
    return Upload(document["session"], document["licence"], (tracks[0], tracks[1]))


@dataclass(frozen=True)
class Analysed:
    """What ingest worked out about one track, before anything is stored."""

    track: Track
    copy: Any  # the track as 16 kHz mono samples
    activity: vad.Activity
    original: dict[str, Any]  # the sample rate, channels and duration of the upload
    measurements: dict[str, Any]


def _analyse(track: Track) -> Analysed:
    """Decode a track, measure it as uploaded, make its 16 kHz copy and find its speech."""
    decoded = audio.decode(track.source)
    mono = audio.downmix(decoded.samples)
    copy = audio.resample(mono, decoded.rate)
    activity = vad.detect(copy)
    return Analysed(
        track,
        copy,
        activity,
        original={
            "sample_rate": decoded.rate,
            "channels": decoded.samples.shape[1],
            "duration": audio.seconds(decoded.samples.shape[0], decoded.rate),
        },
        measurements={
            "sample_rate": decoded.rate,
            "clipped_runs": quality.clipped_runs(decoded.samples),
            "speech_seconds": round(sum(end - start for start, end in activity.spans), 3),
            "longest_silence": quality.longest_silence(
                activity.spans, audio.seconds(copy.size, audio.RATE)
            ),
            "speech_level_dbfs": quality.level_dbfs(mono, decoded.rate, activity.spans),
        },
    )


def _store(session: str, tracks: Sequence[Analysed], out: Path) -> list[dict[str, Any]]:
    """Store each track's original and its copy under the track's prefix. Returns the records.

    Each original is checked against the store before any is written, and both are stored
    before either copy, so a store that already holds a different original stops the run
    before anything of the session is written.
    """
    prefixes = [f"{AUDIO}/{session}/{analysed.track.id}" for analysed in tracks]
    originals = [
        f"{prefix}/original.{analysed.track.container}"
        for prefix, analysed in zip(prefixes, tracks, strict=True)
    ]
    for original, analysed in zip(originals, tracks, strict=True):
        audio.check_original(analysed.track.source, out / original)
    digests = [
        audio.store_original(analysed.track.source, out / original)
        for original, analysed in zip(originals, tracks, strict=True)
    ]
    records = []
    for prefix, original, digest, analysed in zip(
        prefixes, originals, digests, tracks, strict=True
    ):
        track = analysed.track
        normalised = f"{prefix}/normalised.{audio.CODEC}"
        audio.write_flac(out / normalised, analysed.copy)
        records.append(
            {
                "id": track.id,
                "speaker": track.speaker,
                "language": track.language,
                "audio": normalised,
                "codec": audio.CODEC,
                "sample_rate": audio.RATE,
                "channels": 1,
                "duration": audio.seconds(analysed.copy.size, audio.RATE),
                "provenance": [f"human:{track.speaker}"],
                "offset": track.offset,
                "original": {"audio": original, "sha256": digest, **analysed.original},
            }
        )
    return records


def ingest_session(metadata: Path, out: Path) -> dict[str, Any]:
    """Ingest the session that ``metadata`` describes into ``out``, and return the saved result.

    Nothing is written when the metadata or either upload is refused. A track that fails a
    quality check is flagged in the result and stored like any other.

    One ingest of a session stores at a time. Another waits for its turn, and is refused if it
    has none after ``audio.LOCK_WAIT`` seconds.
    """
    metadata, out = Path(metadata), Path(out)
    upload = read_upload(metadata)
    try:
        first, second = (_analyse(track) for track in upload.tracks)
    except audio.AudioError as error:
        raise IngestError(str(error)) from error

    lead = round((first.track.offset - second.track.offset) / vad.HOP_SECONDS)
    correlation, lag = quality.partner_match(
        first.activity.envelope, second.activity.envelope, lead
    )
    first.measurements.update(partner_correlation=correlation, partner_lag=lag)
    second.measurements.update(partner_correlation=correlation, partner_lag=-lag if lag else 0.0)

    spans = sorted(
        (
            (analysed.track.offset + start, analysed.track.id, analysed.track, start, end)
            for analysed in (first, second)
            for start, end in analysed.activity.spans
        ),
        key=lambda span: span[:2],  # by when it begins on the session clock, then by track
    )
    if len(spans) > MAX_SEGMENTS:
        raise IngestError(f"{metadata}: {len(spans)} segments are more than a session can number")
    checks = {
        analysed.track.id: {
            "flags": quality.flags(analysed.measurements),
            "measurements": analysed.measurements,
        }
        for analysed in (first, second)
    }
    # One writer per session, from the two-original preflight through the saved result.
    session_dir = out / AUDIO / upload.session
    session_dir.mkdir(parents=True, exist_ok=True)
    try:
        with audio.exclusive(session_dir / ".ingest.lock"):
            records = _store(upload.session, (first, second), out)
            result = {
                "ingest_version": VERSION,
                "session": upload.session,
                "licence": upload.licence,
                "tracks": records,
                "segments": [
                    {
                        "id": segment_id(number),
                        "track": track.id,
                        "speaker": track.speaker,
                        "language": track.language,
                        "start": start,
                        "end": end,
                    }
                    for number, (_, _, track, start, end) in enumerate(spans, start=1)
                ],
                "qc": {
                    "status": (
                        "needs-review" if any(c["flags"] for c in checks.values()) else "clean"
                    ),
                    "tracks": checks,
                    "thresholds": quality.thresholds(),
                },
            }
            path = result_path(out, upload.session)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    except audio.AudioError as error:  # a different original, or no turn at the session
        raise IngestError(str(error)) from error
    return result


def result_path(out: Path, session: str) -> Path:
    return Path(out) / RESULTS / f"{session}.json"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ingest",
        description=(
            "Ingest one recorded session: keep each uploaded track, write its mono 16 kHz FLAC "
            "copy, run the quality checks and save the segments found on each track."
        ),
    )
    parser.add_argument("metadata", type=Path, help="the session's upload metadata, a JSON file")
    parser.add_argument(
        "--out", type=Path, required=True, help="the directory to store audio and results under"
    )
    args = parser.parse_args(argv)

    try:
        result = ingest_session(args.metadata, args.out)
    except IngestError as error:
        print(error, file=sys.stderr)
        return 1

    flagged = "; ".join(
        f"{track} {', '.join(check['flags'])}"
        for track, check in result["qc"]["tracks"].items()
        if check["flags"]
    )
    count = len(result["segments"])
    print(
        f"{result['session']}: {count} segment{'' if count == 1 else 's'} on 2 tracks, "
        + (f"needs review: {flagged}" if flagged else "clean")
    )
    print(f"saved {result_path(args.out, result['session'])}")
    return 0
