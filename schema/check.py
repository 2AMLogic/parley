"""Check a Parley dataset against its schemas, for speaker leakage and for a sound test set."""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from sources.datafiles import DataFileError, display_path, read_documents

SCHEMA_DIR = Path(__file__).resolve().parent
KINDS = ("session", "speaker", "manifest")
COMMON = "common"
MANIFEST = "manifest.json"
SPEAKERS = "speakers"
SPLITS = ("train", "dev", "test")
TEXTS = ("transcript", "translation")


@dataclass
class DatasetResult:
    """What a dataset check read, and every problem it found."""

    problems: list[str] = field(default_factory=list)
    manifests: int = 0
    sessions: int = 0
    speakers: int = 0


def load_schema(kind: str) -> dict[str, Any]:
    """The schema for records of ``kind``, as read from ``schema/``."""
    if kind not in (*KINDS, COMMON):
        raise ValueError(f"unknown schema {kind!r}; choose one of {', '.join(KINDS)}")
    with (SCHEMA_DIR / f"{kind}.schema.json").open(encoding="utf-8") as handle:
        return json.load(handle)


@cache
def _validators() -> dict[str, Draft202012Validator]:
    """One validator per kind. Each can follow a reference into any of the four schema files."""
    schemas = {kind: load_schema(kind) for kind in (COMMON, *KINDS)}
    resources = [
        (schema["$id"], Resource.from_contents(schema, default_specification=DRAFT202012))
        for schema in schemas.values()
    ]
    registry = Registry().with_resources(resources)
    return {
        kind: Draft202012Validator(
            schema, registry=registry, format_checker=Draft202012Validator.FORMAT_CHECKER
        )
        for kind, schema in schemas.items()
        if kind != COMMON
    }


def validate(document: Any, kind: str) -> list[str]:
    """Problems that keep ``document`` from being a record of ``kind``, each naming its location."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}; choose one of {', '.join(KINDS)}")
    errors = _validators()[kind].iter_errors(document)
    problems = [f"{error.json_path}: {error.message}" for error in errors]
    problems.extend(_non_finite(document))
    return sorted(problems)


def _non_finite(value: Any, where: str = "$") -> Iterator[str]:
    """Every NaN or infinity in ``value``. Python reads them, but they are not JSON numbers."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _non_finite(item, f"{where}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _non_finite(item, f"{where}[{index}]")
    elif isinstance(value, float) and not math.isfinite(value):
        yield f"{where}: {value} is not a finite number"


def _read(path: Path) -> tuple[Any, str | None]:
    """The JSON value ``path`` holds, or a problem that says why it could not be read."""
    try:
        documents = read_documents(path)
    except DataFileError as error:
        return None, f"{display_path(path, Path.cwd())}: {error}"
    if not documents:
        return None, f"{display_path(path, Path.cwd())}: holds no record"
    return documents[0][1], None


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


Assign = Callable[[str, str, str], None]


def _check_session(
    session: dict[str, Any], label: str, recorded: set[str], assign: Assign
) -> list[str]:
    """Problems inside one session record that its schema cannot see, and the splits it assigns."""
    problems = []
    speakers = session["speakers"]
    codes = [speaker["code"] for speaker in speakers]

    for index, speaker in enumerate(speakers):
        assign(speaker["code"], speaker["split"], f"{label}: $.speakers[{index}]")
        if speaker["code"] not in recorded:
            problems.append(
                f"{label}: $.speakers[{index}].code: speaker {speaker['code']} has no record "
                f"in {SPEAKERS}/"
            )
    if codes[0] == codes[1]:
        problems.append(f"{label}: $.speakers: the two speakers are not distinct")

    if speakers[0]["split"] != speakers[1]["split"]:
        problems.append(
            f"{label}: $.speakers: a {speakers[0]['split']!r} speaker and a "
            f"{speakers[1]['split']!r} speaker are in one session, so one of them would be "
            "published in two splits"
        )
    elif session["split"] != speakers[0]["split"]:
        problems.append(
            f"{label}: $.split: split {session['split']!r} is not the speakers' "
            f"{speakers[0]['split']!r}"
        )

    tracks = {track["id"]: track for track in session["tracks"]}
    if sorted(track["speaker"] for track in tracks.values()) != sorted(codes):
        problems.append(f"{label}: $.tracks: the tracks do not have one track per speaker")
    first, second = (PurePosixPath(track["audio"]) for track in session["tracks"])
    if first == second:
        problems.append(
            f"{label}: $.tracks[1].audio: both tracks name the audio file {str(first)!r}"
        )
    for index, track in enumerate(session["tracks"]):
        if track["provenance"] != [f"human:{track['speaker']}"]:
            problems.append(
                f"{label}: $.tracks[{index}].provenance: the track of {track['speaker']} must be "
                f"produced by 'human:{track['speaker']}'"
            )

    if set(session["provenance"]) != {f"human:{code}" for code in codes}:
        problems.append(
            f"{label}: $.provenance: must name both speakers, {codes[0]} and {codes[1]}, as its "
            "only producers"
        )

    ids: set[str] = set()
    spans: dict[str, list[tuple[float, float, int, str]]] = {}
    for index, segment in enumerate(session["segments"]):
        at = f"{label}: $.segments[{index}]"
        track = tracks.get(segment["track"])
        if track is None:
            problems.append(f"{at}.track: {segment['track']!r} is not a track of this session")
        else:
            if segment["speaker"] != track["speaker"]:
                problems.append(
                    f"{at}.speaker: {segment['speaker']!r} is not the speaker on "
                    f"track {track['id']}"
                )
            if segment["end"] > track["duration"]:
                problems.append(f"{at}: {segment['end']} is beyond the end of track {track['id']}")
            spans.setdefault(track["id"], []).append(
                (segment["start"], segment["end"], index, segment["id"])
            )
        if segment["end"] <= segment["start"]:
            problems.append(
                f"{at}: end {segment['end']} does not come after start {segment['start']}"
            )
        if segment["id"] in ids:
            problems.append(f"{at}.id: segment id {segment['id']!r} is used twice")
        ids.add(segment["id"])
        if segment["translation"]["language"] == segment["language"]:
            problems.append(
                f"{at}.translation.language: the translation is in {segment['language']!r}, "
                "the language of the segment"
            )
    for track_id, on_track in spans.items():
        on_track.sort()
        for before, after in zip(on_track, on_track[1:], strict=False):
            if after[0] < before[1]:
                problems.append(
                    f"{label}: $.segments[{after[2]}]: overlaps segment {before[3]} "
                    f"on track {track_id}"
                )

    if session["split"] == "test":
        for index, segment in enumerate(session["segments"]):
            for kind in TEXTS:
                at = f"{label}: $.segments[{index}].{kind}"
                problems.extend(_check_reference(segment[kind], at))

    return problems


def _check_reference(text: dict[str, Any], at: str) -> list[str]:
    """Problems that keep a text of a test session from being a reference.

    A reference is written by people, from scratch, and checked by someone who did not write it.
    """
    problems = []
    model = next((entry for entry in text["provenance"] if entry.startswith("model:")), None)
    if model is not None:
        problems.append(
            f"{at}.provenance: a test text must be produced by people only, not by {model}"
        )
    review = text["review"]
    if review["status"] != "reviewed":
        problems.append(f"{at}.review.status: a test text must be reviewed before it is released")
    elif review["by"] == text["provenance"][0].removeprefix("human:"):
        problems.append(
            f"{at}.review.by: {review['by']} wrote this test text, so another person must review it"
        )
    return problems


Frozen = tuple[list[str], dict[str, tuple[str, str]]]


def _frozen(session: dict[str, Any]) -> Frozen:
    """What a release version fixes in a test session: its speakers and the text of each segment."""
    return (
        [speaker["code"] for speaker in session["speakers"]],
        {
            segment["id"]: (segment["transcript"]["text"], segment["translation"]["text"])
            for segment in session["segments"]
        },
    )


def _change(sessions: dict[str, Frozen], other: dict[str, Frozen]) -> str | None:
    """The first way ``sessions`` and ``other`` differ, or None when these test sessions agree."""
    added = sorted(sessions.keys() - other.keys())
    if added:
        return f"test session {added[0]} is only in this release"
    gone = sorted(other.keys() - sessions.keys())
    if gone:
        return f"test session {gone[0]} is only in the other release"
    for session_id, (speakers, texts) in sessions.items():
        other_speakers, other_texts = other[session_id]
        if speakers != other_speakers:
            return (
                f"test session {session_id} is between {' and '.join(speakers)} here and "
                f"between {' and '.join(other_speakers)} in the other release"
            )
        for segment, (transcript, translation) in texts.items():
            if segment not in other_texts:
                return f"segment {session_id}/{segment} is only in this release"
            if transcript != other_texts[segment][0]:
                return f"the transcript of {session_id}/{segment} differs"
            if translation != other_texts[segment][1]:
                return f"the translation of {session_id}/{segment} differs"
        missing = sorted(other_texts.keys() - texts.keys())
        if missing:
            return f"segment {session_id}/{missing[0]} is only in the other release"
    return None


def check_manifests(manifests: Sequence[Path]) -> DatasetResult:
    """Check the releases whose manifests are given, together.

    A speaker cannot change split between them, and a release name and version keeps one test set.
    Each manifest is read with the speaker and session records beside it. A record that fails its
    schema is reported and takes no further part.
    """
    result = DatasetResult()
    assigned: dict[str, tuple[str, str]] = {}
    test_sets: dict[tuple[str, str], tuple[str, dict[str, Frozen]]] = {}

    def assign(code: str, split: str, where: str) -> None:
        if code in assigned and assigned[code][0] != split:
            other_split, other_where = assigned[code]
            result.problems.append(
                f"{where}: speaker {code} is assigned to split {split!r} here and to split "
                f"{other_split!r} in {other_where}"
            )
        else:
            assigned.setdefault(code, (split, where))

    for manifest in manifests:
        document, problem = _read(manifest)
        if problem is not None:
            result.problems.append(problem)
            continue
        label = display_path(manifest, Path.cwd())
        result.manifests += 1
        errors = validate(document, "manifest")
        result.problems.extend(f"{label}: {error}" for error in errors)
        if errors:
            continue

        recorded: set[str] = set()
        test_set: dict[str, Frozen] = {}
        for path in sorted((manifest.parent / SPEAKERS).glob("*.json")):
            record, problem = _read(path)
            if problem is not None:
                result.problems.append(problem)
                continue
            if isinstance(record, dict) and isinstance(record.get("code"), str):
                recorded.add(record["code"])
            errors = validate(record, "speaker")
            speaker_label = display_path(path, Path.cwd())
            result.problems.extend(f"{speaker_label}: {error}" for error in errors)
            if errors:
                continue
            result.speakers += 1
            code = record["code"]
            if path.name != f"{code}.json":
                result.problems.append(
                    f"{speaker_label}: $.code: the record of speaker {code} must be named "
                    f"{code}.json"
                )
            if record["provenance"] != [f"human:{code}"]:
                result.problems.append(
                    f"{speaker_label}: $.provenance: the record of {code} must be produced by "
                    f"'human:{code}'"
                )
            assign(record["code"], record["split"], f"{speaker_label}: $.split")

        listed: set[str] = set()
        for index, item in enumerate(document["items"]):
            at = f"{label}: $.items[{index}]"
            if item["id"] in listed:
                result.problems.append(f"{at}.id: session {item['id']} is listed twice")
            listed.add(item["id"])
            path = manifest.parent / item["path"]
            if not path.is_file():
                result.problems.append(f"{at}.path: {item['path']}: not found")
                continue
            session, problem = _read(path)
            if problem is not None:
                result.problems.append(problem)
                continue
            errors = validate(session, "session")
            session_label = display_path(path, Path.cwd())
            result.problems.extend(f"{session_label}: {error}" for error in errors)
            if errors:
                continue
            result.sessions += 1
            result.problems.extend(_check_session(session, session_label, recorded, assign))
            for name in ("id", "split", "licence"):
                if item[name] != session[name]:
                    what = "the session record" if name == "id" else f"session {session['id']}"
                    result.problems.append(
                        f"{at}.{name}: {item[name]!r} is not the {name} {session[name]!r} of {what}"
                    )
            if item["provenance"] != session["provenance"]:
                result.problems.append(
                    f"{at}.provenance: {item['provenance']!r} is not the provenance of "
                    f"session {session['id']}"
                )
            if session["split"] == "test":
                test_set[session["id"]] = _frozen(session)

        release = (document["name"], document["version"])
        if release not in test_sets:
            test_sets[release] = (label, test_set)
            continue
        other_label, other = test_sets[release]
        change = _change(test_set, other)
        if change is not None:
            result.problems.append(
                f"{label}: $.items: the test set differs from {other_label}: {change}"
            )

    return result


def _report(problems: list[str], ok: str) -> int:
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        print(f"{_count(len(problems), 'problem')} found", file=sys.stderr)
        return 1
    print(ok)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m schema.check",
        description=(
            "Check a Parley dataset against its schemas, for speaker leakage and for a sound "
            f"test set. Without --kind, each PATH is a release directory that holds {MANIFEST}, "
            "or a manifest file."
        ),
    )
    parser.add_argument(
        "--kind",
        choices=KINDS,
        help="validate each PATH as a record of this kind, and do not check a dataset",
    )
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args(argv)

    if args.kind:
        problems: list[str] = []
        valid: list[str] = []
        for path in args.paths:
            document, problem = _read(path)
            if problem is not None:
                problems.append(problem)
                continue
            errors = validate(document, args.kind)
            problems.extend(f"{display_path(path, Path.cwd())}: {error}" for error in errors)
            if not errors:
                valid.append(f"OK: {path} is a valid {args.kind}")
        return _report(problems, "\n".join(valid))

    manifests = []
    for path in args.paths:
        manifest = path / MANIFEST if path.is_dir() else path
        if not manifest.is_file():
            print(f"{path}: {MANIFEST} not found", file=sys.stderr)
            return 2
        manifests.append(manifest)

    result = check_manifests(manifests)
    summary = (
        f"OK: {_count(result.manifests, 'manifest')}, {_count(result.sessions, 'session')} and "
        f"{_count(result.speakers, 'speaker record')} checked"
    )
    return _report(result.problems, summary)


if __name__ == "__main__":
    sys.exit(main())
