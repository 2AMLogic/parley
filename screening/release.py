"""The release check: whether a candidate release may go out.

It fails when a segment was never screened, when a text or a segment's place changed since it was
screened, when a flag or a held decision is unresolved, when the decisions leave no valid release,
or when the candidate does not show the decisions the reviewer made.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from screening.apply import (
    Plan,
    audio_spans,
    plan_problems,
    plan_session,
    render_session,
    render_track,
)
from screening.audio import AudioError, interval_problems, read
from screening.records import read_manifest, read_session, session_records
from screening.screen import fill_digest, load_fill
from screening.state import FIELDS, SessionState, StateError, digest, load_state, state_path


def _screen_problems(
    sid: str, record: dict[str, Any], state: SessionState, fills_dir: Path | None
) -> list[str]:
    """Why ``state`` does not cover ``record`` as it stands, or leaves something unresolved."""
    problems = []
    if state.fill is None:
        problems.append(f"{sid}: names were not screened: {state.fill_problem}")
    elif fills_dir is not None:
        kept, _ = load_fill(fills_dir, record)
        if (fill_digest(kept) if kept else None) != state.fill:
            problems.append(f"{sid}: the saved fill changed since screening; screen it again")
    for segment in record["segments"]:
        for name in FIELDS:
            current = digest(segment[name]["text"])
            screened = state.fields.get(segment["id"], {}).get(name)
            if screened is None:
                problems.append(f"{sid}/{segment['id']}.{name}: not screened")
            elif screened != current:
                problems.append(
                    f"{sid}/{segment['id']}.{name}: changed since screening; screen it again"
                )
    return problems


def _ordered(record: dict[str, Any]) -> dict[str, Any]:
    return {
        **record,
        "tracks": sorted(record["tracks"], key=lambda t: t["id"]),
        "segments": sorted(record["segments"], key=lambda s: s["id"]),
    }


def _difference(expected: Any, found: Any, where: str = "$") -> str:
    """Where ``found`` first differs from ``expected``, as a path; never what either holds."""
    if isinstance(expected, dict) and isinstance(found, dict):
        for key in sorted(set(expected) | set(found)):
            if key not in found:
                return f"{where}.{key} (missing)"
            if key not in expected:
                return f"{where}.{key} (unexpected)"
            found_difference = _difference(expected[key], found[key], f"{where}.{key}")
            if found_difference:
                return found_difference
        return ""
    if isinstance(expected, list) and isinstance(found, list):
        if len(expected) != len(found):
            return f"{where} ({len(found)} items where the screened output has {len(expected)})"
        for index, (one, other) in enumerate(zip(expected, found, strict=True)):
            found_difference = _difference(one, other, f"{where}[{index}]")
            if found_difference:
                return found_difference
        return ""
    return "" if expected == found else where


def check_release(
    candidate: Path, originals: Path, state_dir: Path, fills_dir: Path | None = None
) -> list[str]:
    """Every problem that keeps ``candidate``, built from ``originals``, from being released.

    ``state_dir`` holds the review records of the screening of ``originals``. With ``fills_dir``,
    each session's saved fill is compared with the one its screening used.
    """
    manifest, problem = read_manifest(originals)
    if problem:
        return [problem]
    candidate_manifest, problem = read_manifest(candidate)
    if problem:
        return [f"candidate: {problem}"]
    candidate, originals = Path(candidate), Path(originals)
    candidate_paths = {item["id"]: item["path"] for item in candidate_manifest["items"]}
    problems: list[str] = []
    if not candidate_paths:
        problems.append("candidate: lists no session; a release needs at least one")
    source_ids = set()
    listed = {Path(path) for path in candidate_paths.values()}
    listed.add(Path("manifest.json"))
    listed.update(p.relative_to(originals) for p in (originals / "speakers").glob("*.json"))
    for item, (sid, record, problem) in zip(
        manifest["items"], session_records(originals, manifest), strict=True
    ):
        source_ids.add(sid)
        if problem:
            problems.append(problem)
            continue
        if sid in candidate_paths:
            listed.update(Path(track["audio"]) for track in record["tracks"])
        path = state_path(state_dir, sid)
        if not path.is_file():
            problems.append(f"{sid}: not screened")
            continue
        try:
            state = load_state(path)
        except StateError as error:
            problems.append(f"{path}: {error}")
            continue
        plan = plan_session(record, state)
        if plan is None:
            if sid in candidate_paths:
                problems.append(
                    f"candidate/{sid}: personal data was confirmed here, so the session must be "
                    "left out"
                )
            for rel in (item["path"], *(track["audio"] for track in record["tracks"])):
                if (candidate / rel).exists():
                    problems.append(f"candidate/{rel}: file from excluded session {sid}")
                    listed.add(Path(rel))  # already reported, even if another session lists it
            continue
        problems.extend(_screen_problems(sid, record, state, fills_dir))
        intervals = interval_problems(originals, record, state)
        errors = plan_problems(record, state, plan, intervals)
        problems.extend(errors)
        problems.extend(
            f"{flag.id}: {reason}"
            for flag, reason in state.unresolved(intervals)
            if reason != intervals.get(flag.segment)  # said once already, of the segment
        )
        if errors:
            continue
        if sid not in candidate_paths:
            problems.append(f"candidate/{sid}: missing")
            continue
        if item["path"] != candidate_paths[sid]:
            problems.append(f"candidate/{sid}: session path differs from the screened manifest")
            continue
        problems.extend(_compare_session(candidate, originals, item, record, plan))
    for sid in sorted(candidate_paths.keys() - source_ids):
        problems.append(f"candidate/{sid}: is not among the screened sessions")
    for path in sorted(candidate.rglob("*")):
        relative = path.relative_to(candidate)
        if path.is_symlink():
            problems.append(f"candidate/{relative}: release files must not be symbolic links")
        elif (
            path.is_file()
            and relative not in listed
            and (
                relative.parts[0] in ("audio", "sessions")
                or path.suffix.lower() in (".json", ".wav", ".flac")
            )
        ):
            problems.append(f"candidate/{relative}: unlisted release file")
    return problems


def _compare_session(
    candidate: Path, originals: Path, item: dict, record: dict, plan: Plan
) -> list[str]:
    """Check this record and compare one decoded track at a time."""
    sid = record["id"]
    found, problem = read_session(candidate / item["path"], sid)
    if problem:
        return [f"candidate/{sid}: {problem}"]
    problems = []
    if difference := _difference(_ordered(render_session(record, plan)), _ordered(found)):
        problems.append(f"candidate/{sid}: {difference} differs from the screened output")
    spans = audio_spans(record, plan)
    for track in record["tracks"]:
        try:
            expected, rate, subtype = render_track(originals, track, spans[track["id"]])
            samples, found_rate, found_subtype = read(candidate / track["audio"])
        except AudioError as error:
            problems.append(f"candidate/{sid}: {error}")
            continue
        if rate != found_rate or subtype != found_subtype or not np.array_equal(samples, expected):
            problems.append(f"candidate/{track['audio']}: differs from the screened audio")
    return problems
