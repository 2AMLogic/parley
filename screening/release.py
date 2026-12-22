"""The release check: whether a candidate release may go out.

It fails when a segment was never screened, when a text changed since it was screened, when a flag
is unresolved, or when the candidate does not show the decisions the reviewer made.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from screening.apply import Plan, audio_spans, plan_session, render_session, render_track
from screening.audio import AudioError, read
from screening.records import read_manifest, read_record, session_records
from screening.screen import fill_digest, load_fill
from screening.state import FIELDS, StateError, digest, load_state, state_path

Rendered = tuple[dict[str, Any], dict[str, tuple[np.ndarray, int]]]


def _screen_problems(
    sid: str, record: dict[str, Any], state: Any, fills_dir: Path | None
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
    problems.extend(f"{flag.id}: {reason}" for flag, reason in state.unresolved())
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
    screened: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    expected: dict[str, Rendered | None] = {}
    for item, (sid, record, problem) in zip(
        manifest["items"], session_records(originals, manifest), strict=True
    ):
        if problem:
            problems.append(problem)
            continue
        screened[sid] = (item, record)
        path = state_path(state_dir, sid)
        if not path.is_file():
            problems.append(f"{sid}: not screened")
            continue
        try:
            state = load_state(path)
        except StateError as error:
            problems.append(f"{path}: {error}")
            continue
        problems.extend(_screen_problems(sid, record, state, fills_dir))
        plan = plan_session(record, state)
        if plan is None:
            expected[sid] = None
            continue
        try:
            expected[sid] = _render(originals, record, plan)
        except AudioError as error:
            problems.append(str(error))

    for sid, rendered in expected.items():
        item, record = screened[sid]
        if rendered is None:
            if sid in candidate_paths:
                problems.append(
                    f"candidate/{sid}: personal data was confirmed here, so the session must be "
                    "left out"
                )
            for stray in (
                candidate / item["path"],
                *(candidate / t["audio"] for t in record["tracks"]),
            ):
                if stray.exists():
                    problems.append(
                        f"candidate/{stray.relative_to(candidate)}: personal data was confirmed in "
                        f"{sid}, so this file must not ship"
                    )
            continue
        if sid not in candidate_paths:
            problems.append(f"candidate/{sid}: missing")
            continue
        new_record, tracks = rendered
        found, problem = read_record(candidate / candidate_paths[sid])
        if problem:
            problems.append(f"candidate/{sid}: {problem}")
            continue
        if difference := _difference(_ordered(new_record), _ordered(found)):
            problems.append(f"candidate/{sid}: {difference} differs from the screened output")
        for track in record["tracks"]:
            try:
                samples, rate, _ = read(candidate / track["audio"])
            except AudioError as error:
                problems.append(f"candidate/{sid}: {error}")
                continue
            if rate != tracks[track["id"]][1] or not np.array_equal(
                samples, tracks[track["id"]][0]
            ):
                problems.append(f"candidate/{track['audio']}: differs from the screened audio")
    for sid in candidate_paths:
        if sid not in screened:
            problems.append(f"candidate/{sid}: is not among the screened sessions")
    return problems


def _render(originals: Path, record: dict[str, Any], plan: Plan) -> Rendered:
    """The session record and the audio the release copy must hold."""
    new_record = render_session(record, plan)
    spans = audio_spans(record, plan)
    tracks = {}
    for track in record["tracks"]:
        data, rate, _ = render_track(originals, track, spans[track["id"]])
        tracks[track["id"]] = (data, rate)
    return new_record, tracks
