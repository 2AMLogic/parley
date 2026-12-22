"""Apply a reviewer's decisions to a copy of a release.

A mask hides its span in the text and silences the segment's speech. A drop takes the segment, its
text and its speech out. A session whose personal data was confirmed is left out whole. The private
originals are never changed.
"""

from __future__ import annotations

import copy
import json
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from screening import audio
from screening.audio import AudioError, Spans
from screening.records import read_manifest, session_records
from screening.state import FIELDS, Partner, SessionState, StateError, load_state, state_path

MASK = "[redacted]"


@dataclass
class Plan:
    """What a release copy of one session leaves out or hides, decided from its review record."""

    dropped: set[str] = field(default_factory=set)
    masks: dict[str, dict[str, list[tuple[int, int]] | None]] = field(default_factory=dict)
    partners: dict[str, Partner] = field(default_factory=dict)


def plan_session(session: dict[str, Any], state: SessionState) -> Plan | None:
    """The plan for ``session`` under the dispositions in ``state``, or ``None`` to leave it out.

    Each mask hides its entire counterpart field because review records have no word alignment.
    """
    if state.excluded:
        return None
    plan = Plan(dropped=state.dropped())
    for segment in session["segments"]:
        sid = segment["id"]
        masked = {name: [(f.start, f.end) for f in state.masked(sid, name)] for name in FIELDS}
        if not masked["transcript"] and not masked["translation"]:
            continue
        plan.masks[sid] = {
            "transcript": None if masked["translation"] else masked["transcript"],
            "translation": None if masked["transcript"] else masked["translation"],
        }
    touched = plan.dropped | set(plan.masks)
    plan.partners = {sid: state.partners[sid] for sid in touched if sid in state.partners}
    return plan


def plan_problems(record: dict[str, Any], plan: Plan, interval_errors: dict[str, str]) -> list[str]:
    """Reasons the recording cannot be rendered under this plan."""
    sid = record["id"]
    problems = [f"{sid}/{segment}: {why}" for segment, why in interval_errors.items()]
    if all(seg["id"] in plan.dropped for seg in record["segments"]):
        problems.append(f"{sid}: dropping every segment leaves no publishable session")
    return problems


def audio_spans(session: dict[str, Any], plan: Plan) -> dict[str, Spans]:
    """For each track, the spans to cut and the spans to silence, in that track's own time.

    A segment's speech is cut or silenced on its own track over its whole interval. Where the same
    speech sits on the other track comes from the segment's ``Partner``; it is silenced, never cut,
    so the other speaker's own words keep their place.
    """
    tracks = [track["id"] for track in session["tracks"]]
    spans: dict[str, Spans] = {track_id: ([], []) for track_id in tracks}
    for segment in session["segments"]:
        sid, own, interval = (
            segment["id"],
            spans[segment["track"]],
            (segment["start"], segment["end"]),
        )
        if sid in plan.dropped:
            own[0].append(interval)
        elif sid in plan.masks:
            own[1].append(interval)
        if sid in plan.dropped or sid in plan.masks:
            partner = next(track_id for track_id in tracks if track_id != segment["track"])
            other = plan.partners[sid].span(*interval) if sid in plan.partners else None
            if other:
                spans[partner][1].append(other)
    return spans


def _mask(text: str, spans: Sequence[tuple[int, int]]) -> str:
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + MASK + text[end:]
    return text


def _ms(frames: int, rate: int) -> float:
    """``frames`` samples at ``rate`` as seconds, in whole milliseconds as the format has them."""
    return (frames * 1000 // rate) / 1000


def render_session(session: dict[str, Any], plan: Plan) -> dict[str, Any]:
    """The session record of the release copy: dropped segments gone, masks in, times moved up.

    A cut shortens its track, so every segment after it on that track moves earlier by what was cut
    before it. Its new times are written to a millisecond.
    """
    record = copy.deepcopy(session)
    record["segments"] = [
        segment for segment in record["segments"] if segment["id"] not in plan.dropped
    ]
    for segment in record["segments"]:
        for name, spans in plan.masks.get(segment["id"], {}).items():
            segment[name]["text"] = MASK if spans is None else _mask(segment[name]["text"], spans)
    for track in record["tracks"]:
        cuts = [
            (segment["start"], segment["end"])
            for segment in session["segments"]
            if segment["track"] == track["id"] and segment["id"] in plan.dropped
        ]
        if not cuts:
            continue
        rate = track["sample_rate"]
        cut = audio.cut_samples(cuts, rate, round(track["duration"] * rate))
        for segment in record["segments"]:
            if segment["track"] != track["id"]:
                continue
            shift = audio.removed_before(cut, audio.sample(segment["start"], rate))
            if shift:
                segment["start"] = _ms(audio.sample(segment["start"], rate) - shift, rate)
                segment["end"] = _ms(audio.sample(segment["end"], rate, up=True) - shift, rate)
        removed = sum(b - a for a, b in cut)
        track["duration"] = _ms(round(track["duration"] * rate) - removed, rate)
    return record


def render_track(originals: Path, track: dict[str, Any], spans: Spans) -> tuple[Any, int, str]:
    """The samples of one track of the release copy, with its sample rate and subtype."""
    data, rate, subtype = audio.read(Path(originals) / track["audio"])
    return audio.render(data, rate, *spans), rate, subtype


def _write_json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _write_session(
    originals: Path, out: Path, item: dict[str, Any], record: dict[str, Any], plan: Plan
) -> list[str]:
    """Write one session's record and audio into ``out``; the problems that stopped it, if any."""
    new_record = render_session(record, plan)
    spans = audio_spans(record, plan)
    rendered, problems = [], []
    for track in new_record["tracks"]:
        try:
            rendered.append((track, render_track(originals, track, spans[track["id"]])))
        except AudioError as error:
            problems.append(str(error))
    if problems:
        return problems
    for track, (data, rate, subtype) in rendered:
        audio.write(out / track["audio"], data, rate, subtype)
    _write_json(out / item["path"], new_record)
    return []


def apply_release(originals: Path, state_dir: Path, out: Path) -> list[str]:
    """Write the release copy of ``originals`` under ``out`` with every recorded decision applied.

    A session whose review record cannot be read, or whose audio cannot be, is reported and not
    written. One without a record yet is copied as it is: the release check, not this step, decides
    whether it may pass.
    """
    manifest, problem = read_manifest(originals)
    if problem:
        return [problem]
    originals, out = Path(originals).resolve(), Path(out).resolve()
    for private in (originals, Path(state_dir).resolve()):
        if out.is_relative_to(private) or private.is_relative_to(out):
            return [f"{out}: output must be disjoint from the originals and review records"]
    try:
        out.mkdir(parents=True)
    except FileExistsError:
        return [f"{out}: output already exists; choose a fresh directory"]
    problems, items = [], []
    for item, (sid, record, problem) in zip(
        manifest["items"], session_records(originals, manifest), strict=True
    ):
        if problem:
            problems.append(problem)
            continue
        state = None
        path = state_path(state_dir, sid)
        if path.is_file():
            try:
                state = load_state(path)
            except StateError as error:
                problems.append(f"{path}: {error}")
                continue
        plan = plan_session(record, state) if state else Plan()
        if plan is None:
            continue
        if state:
            intervals = audio.interval_problems(originals, record, state)
            if errors := plan_problems(record, plan, intervals):
                problems.extend(errors)
                continue
        found = _write_session(originals, out, item, record, plan)
        if found:
            problems += found
            continue
        items.append(item)
    (out / "speakers").mkdir(exist_ok=True)
    for speaker in sorted((originals / "speakers").glob("*.json")):
        shutil.copyfile(speaker, out / "speakers" / speaker.name)
    _write_json(out / "manifest.json", {**manifest, "items": items})
    return problems
