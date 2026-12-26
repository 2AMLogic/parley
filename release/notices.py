"""The dataset card, the licence file and the attribution file of a release."""

from __future__ import annotations

import shutil
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

from release.record import committed_input
from schema.check import validate
from screening.records import read_manifest, read_record, session_records
from sources.register import Source

CARD = "README.md"
LICENCE = "LICENSE"
ATTRIBUTION = "ATTRIBUTION.md"
SPEAKERS = "speakers"
LICENCE_TEXTS = {"CC-BY-4.0": "LICENSES/CC-BY-4.0.txt", "Apache-2.0": "LICENSE"}
SPLITS = ("train", "dev", "test")
FORMAT = "https://github.com/2AMLogic/parley/blob/main/docs/dataset-format.md"
PROJECT = "https://github.com/2AMLogic/parley"
PUBLISHER = "Two AM Logic, Inc."
UN_SOURCE = "un-parallel-corpus"
UN_ACKNOWLEDGEMENT = (
    "The United Nations is the source of the information in the United Nations Parallel Corpus "
    "and is acknowledged here as that source, as its disclaimer asks."
)


def write_notices(
    release: Path, root: Path, sources: Sequence[Source], *, commit: str | None = None
) -> list[str]:
    """Write the card, the licence and the attribution file into ``release``.

    Every number in the card is counted from the records the release holds, and the attribution
    file carries the notice of each source in ``sources``. The licence file is the text the
    repository at ``root`` keeps for the release's licence, read from ``commit`` when given.
    What stops a file from being written is returned, and the build fails on it.
    """
    manifest, problem = read_manifest(release)
    if problem:
        return [problem]
    release, root = Path(release), Path(root)
    licence = manifest.get("licence")
    kept = LICENCE_TEXTS.get(licence) if isinstance(licence, str) else None
    if kept is None or (commit is None and not (root / kept).is_file()):
        return [
            f"{licence}: the text of this licence is not kept in the repository at {root}, so "
            f"{LICENCE} cannot be written"
        ]
    if commit is None:
        shutil.copyfile(root / kept, release / LICENCE)
    else:
        try:
            (release / LICENCE).write_bytes(committed_input(root, commit, kept))
        except (OSError, ValueError) as error:
            return [str(error)]
    _write(release / CARD, dataset_card(release, manifest))
    _write(release / ATTRIBUTION, attribution(manifest, sources))
    return []


def dataset_card(release: Path, manifest: dict[str, Any]) -> str:
    """The dataset card: what the release is, what it holds, and what was checked to build it."""
    sessions = _valid("session", _sessions(release, manifest))
    speakers = _valid("speaker", _speaker_records(release))
    name, version = _title(manifest.get("name")), manifest.get("version")
    licence, date = manifest.get("licence"), manifest.get("date")
    languages = sorted(
        {
            language
            for session in sessions
            for segment in session["segments"]
            for language in (segment["language"], segment["translation"]["language"])
        }
    )
    segments = sum(len(session["segments"]) for session in sessions)
    seconds = sum(track["duration"] for session in sessions for track in session["tracks"])
    in_split: Counter[str] = Counter()
    for session in sessions:
        in_split[session["split"]] += sum(track["duration"] for track in session["tracks"])
    by_split = Counter(session["split"] for session in sessions)
    heard = Counter(speaker["split"] for speaker in speakers)
    splits = [
        f"| {split} | {by_split[split]} | {heard[split]} | {_length(in_split[split])} |"
        for split in SPLITS
        if by_split[split] or heard[split]
    ]
    lines = [
        "---",
        f"license: {str(licence).lower()}",
        *(("language:", *(f"  - {language}" for language in languages)) if languages else ()),
        f"pretty_name: {name}",
        "task_categories:",
        "  - automatic-speech-recognition",
        "  - translation",
        "tags:",
        "  - speech",
        "  - conversation",
        "  - english",
        "  - spanish",
        "---",
        "",
        f"# {name}, version {version}",
        "",
        "Parley is an open dataset of everyday English–Spanish conversational speech: short "
        "role-play conversations between two speakers, each stretch of speech with a transcript "
        "and a translation.",
        f"This release holds {_count(len(sessions), 'session')} between "
        f"{_count(len(speakers), 'speaker')}, {_count(segments, 'segment')} and "
        f"{_length(seconds)} of audio.",
        "",
        "The records follow the Parley dataset format: `manifest.json`, one record per speaker "
        f"in `{SPEAKERS}/`, one per session in `sessions/`, and each track's audio where its "
        "record points.",
        f"Every text's record says who produced it and whether it was reviewed. The format is "
        f"documented at {FORMAT}.",
        "",
        "## Summary",
        "",
        "| | |",
        "|---|---|",
        f"| Release | `{manifest.get('name')}`, version `{version}` |",
        f"| Date | {date} |",
        f"| Licence | {licence}; the licence text is in `{LICENCE}` |",
        f"| Languages | {', '.join(languages)} |",
        f"| Sessions | {len(sessions)} |",
        f"| Speakers | {len(speakers)} |",
        f"| Segments | {segments} |",
        f"| Audio | {_length(seconds)} |",
        "",
        "## Splits",
        "",
        "| Split | Sessions | Speakers | Audio |",
        "|---|---:|---:|---|",
        *splits,
        "",
        "A split belongs to a speaker, never to a session or a segment, so no speaker is on both "
        "sides of an evaluation.",
        "Take a split by taking whole sessions whose `split` is that split.",
        "",
        "## What was checked before this release",
        "",
        "The build keeps no release unless every one of these passes:",
        "",
        "- Every session was screened for personal data and a reviewer settled every flag it "
        "raised; a session with confirmed personal data is left out.",
        "- No speaker code on the withdrawal list is anywhere in the release.",
        "- The records follow their schemas, each speaker is in one split only, and the texts of "
        "a test session are references written and reviewed by people.",
        "- Every source named for the release is accepted by the licence register.",
        "- Every track's audio is present and is the audio its record describes.",
        "",
        "## Licence and attribution",
        "",
        f"The release is under the `{licence}` licence.",
        f"How to credit it, and the notices of every source it draws on, are in `{ATTRIBUTION}`.",
        "",
    ]
    return "\n".join(lines)


def attribution(manifest: dict[str, Any], sources: Sequence[Source]) -> str:
    """The attribution file: how to credit Parley, and the notice of each source it draws on."""
    name, version = _title(manifest.get("name")), manifest.get("version")
    lines = [
        "# Attribution",
        "",
        "## Parley",
        "",
        f"{name}, version {version}, is released under the licence named in `{LICENCE}` "
        f"({manifest.get('licence')}).",
        "",
        "When you use this release, credit:",
        "",
        f"> {PUBLISHER} ({str(manifest.get('date'))[:4]}). {name}, version {version}. {PROJECT}",
        "",
        "## Sources",
        "",
    ]
    if not sources:
        return "\n".join([*lines, "No external source is named for this release.", ""])
    return "\n".join(
        [
            *lines,
            "This release draws on the sources below.",
            "Each licence statement is the source's own, as the register recorded it on the day it "
            "was read.",
            "",
            *(line for source in sources for line in _notice(source)),
            "",
        ]
    )


def _notice(source: Source) -> list[str]:
    lines = [
        f"- **{source.name}**, version {source.version}. Licence: {source.licence}. <{source.url}>"
    ]
    if source.id == UN_SOURCE:
        lines.append(f"  - {UN_ACKNOWLEDGEMENT}")
    lines.append(
        f"  - Licence statement, read on {source.licence_read_on} at <{source.licence_url}>: "
        f'"{source.licence_statement}"'
    )
    if source.citation is not None:
        lines.append(f"  - Citation: {source.citation}")
    if source.notes is not None:
        lines.append(f"  - Notes: {source.notes}")
    return lines


def _sessions(release: Path, manifest: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for _, record, problem in session_records(release, manifest):
        if problem is None and record is not None:
            yield record


def _speaker_records(release: Path) -> Iterator[dict[str, Any]]:
    for path in sorted((Path(release) / SPEAKERS).glob("*.json")):
        record, problem = read_record(path)
        if problem is None and record is not None:
            yield record


def _valid(kind: str, records: Iterable[Any]) -> list[dict[str, Any]]:
    """The records that follow their schema; a release ships only once every one does."""
    return [record for record in records if not validate(record, kind)]


def _title(name: Any) -> str:
    return str(name).replace("-", " ").title()


def _length(seconds: float) -> str:
    if seconds >= 3600:
        return f"{seconds / 3600:.1f} hours"
    if seconds >= 60:
        return f"{seconds / 60:.1f} minutes"
    return f"{seconds:.1f} seconds"


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
