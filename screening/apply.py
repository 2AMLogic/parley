"""Apply a reviewer's decisions to a copy of a release.

A mask hides its span in the text and silences the segment's speech. A drop takes the segment, its
text and its speech out. A session whose personal data was confirmed is left out whole. A mask or a
drop that an edit took from its segment is silenced where the reviewer decided on it, once a
reviewer settles it so. The private originals are never changed.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from screening import audio
from screening.audio import AudioError, Spans
from screening.records import read_manifest, session_records
from screening.state import (
    FIELDS,
    MASKED,
    Hold,
    Partner,
    SessionState,
    StateError,
    load_state,
    state_path,
)

MASK = "[redacted]"


@dataclass
class Plan:
    """What a release copy of one session leaves out or hides, decided from its review record."""

    dropped: set[str] = field(default_factory=set)
    masks: dict[str, dict[str, list[tuple[int, int]] | None]] = field(default_factory=dict)
    partners: dict[str, Partner] = field(default_factory=dict)
    holds: list[Hold] = field(default_factory=list)


def plan_session(session: dict[str, Any], state: SessionState) -> Plan | None:
    """The plan for ``session`` under the dispositions in ``state``, or ``None`` to leave it out.

    Each mask hides its entire counterpart field because review records have no word alignment.
    """
    if state.exclusion:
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
    plan.holds = [hold for hold in state.holds if hold.disposition == MASKED]
    return plan


def plan_problems(
    record: dict[str, Any], state: SessionState, plan: Plan, interval_errors: dict[str, str]
) -> list[str]:
    """Reasons the recording cannot be rendered under this plan.

    A segment that is not where it was screened comes first, and alone: nothing else can be said
    of a record until it is screened again. Then an interval that does not fit the recording, a
    held decision nobody settled, and drops that leave no valid session behind.
    """
    sid = record["id"]
    if moved := state.moved(record):
        return [f"{sid}/{segment}: {why}; screen it again" for segment, why in moved.items()]
    problems = [
        f"{sid}/{segment}: {why}" for segment, why in interval_errors.items() if "/" not in segment
    ]
    problems += [f"{hold.id}: {why}" for hold, why in state.outstanding(interval_errors)]
    return problems + _left_invalid(record, plan)


def _left_invalid(record: dict[str, Any], plan: Plan) -> list[str]:
    """What the drops of ``plan`` leave of ``record`` that no release can hold.

    The dataset format wants a session to have a segment, a track to have audio, and the segments
    of a track to follow one another inside it. Only a track with a cut is looked at: the times of
    any other are the record's own.
    """
    sid = record["id"]
    rendered = render_session(record, plan)
    if not rendered["segments"]:
        return [f"{sid}: dropping every segment leaves no publishable session"]
    problems = []
    cut = {seg["track"] for seg in record["segments"] if seg["id"] in plan.dropped}
    for track in rendered["tracks"]:
        if track["id"] not in cut:
            continue
        if track["duration"] <= 0:
            problems.append(
                f"{sid}: the drops leave no audio on track {track['id']}, so no valid session "
                "is left to publish"
            )
            continue
        end = 0.0
        for segment in sorted(
            (seg for seg in rendered["segments"] if seg["track"] == track["id"]),
            key=lambda seg: (seg["start"], seg["end"]),
        ):
            if not end <= segment["start"] < segment["end"] <= track["duration"]:
                problems.append(
                    f"{sid}/{segment['id']}: the drops leave it no valid time on track "
                    f"{track['id']}"
                )
            end = max(end, segment["end"])
    return problems


def audio_spans(session: dict[str, Any], plan: Plan) -> dict[str, Spans]:
    """For each track, the spans to cut and the spans to silence, in that track's own time.

    A segment's speech is cut or silenced on its own track over its whole interval. Where the same
    speech sits on the other track comes from the segment's ``Partner``; it is silenced, never cut,
    so the other speaker's own words keep their place. A held decision settled as a mask is
    silenced the same way, at the place the reviewer decided on.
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
    for hold in plan.holds:
        interval = (hold.place.start, hold.place.end)
        spans[hold.place.track][1].append(interval)
        other = hold.partner.span(*interval) if hold.partner else None
        if other:
            partner = next(track_id for track_id in tracks if track_id != hold.place.track)
            spans[partner][1].append(other)
    return spans


def _mask(text: str, spans: Sequence[tuple[int, int]]) -> str:
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + MASK + text[end:]
    return text


def render_session(session: dict[str, Any], plan: Plan) -> dict[str, Any]:
    """The session record of the release copy: dropped segments gone, masks in, times moved up.

    A cut shortens its track, so every time on that track moves earlier by what was cut before
    it. One rule, ``audio.moved``, places every start, every end and the duration, so two segments
    that met still meet and none overlaps. The new times are written to a millisecond.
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
        cut = audio.cut_samples(cuts, rate, audio.sample(track["duration"], rate, up=True))
        length = audio.sample(track["duration"], rate)
        times = [(track, "duration")]
        for segment in record["segments"]:
            if segment["track"] == track["id"]:
                times += [(segment, "start"), (segment, "end")]
        for holder, key in times:
            new = audio.moved(holder[key], cut, rate, length)
            if new != holder[key]:
                holder[key] = new
    return record


def render_track(originals: Path, track: dict[str, Any], spans: Spans) -> tuple[Any, int, str]:
    """The samples of one track of the release copy, with its sample rate and subtype."""
    data, rate, subtype = audio.read(Path(originals) / track["audio"])
    # Encoding zero in A-law and decoding to int16 yields +8. This value also
    # encodes to the same silence, so the writer and release check share one render.
    silence = 8 if subtype == "ALAW" else 0
    return audio.render(data, rate, *spans, silence=silence), rate, subtype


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


@contextmanager
def staging_for(out: Path) -> Iterator[Path]:
    """A path in a private directory beside ``out``, to build at and then rename to ``out``.

    Nothing is at ``out`` while its files are written, so another program, such as the payout
    export, cannot put a file among them before the manifest says what the directory is.
    Whatever was not renamed is removed.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    holding = Path(tempfile.mkdtemp(prefix=f".{out.name}.", dir=out.parent))
    try:
        yield holding / out.name
    finally:
        shutil.rmtree(holding, ignore_errors=True)


def apply_release(originals: Path, state_dir: Path, out: Path) -> list[str]:
    """Write the release copy of ``originals`` under ``out`` with every recorded decision applied.

    A session whose review record cannot be read, or whose audio cannot be, is reported and not
    written. So is one whose record was edited under its screen, or holds a decision nobody
    settled. One without a record yet is copied as it is: the release check, not this step,
    decides whether it may pass. A copy left without a session is reported: it is not a release.

    The copy is built beside ``out`` and moved there once its manifest is written.
    """
    manifest, problem = read_manifest(originals)
    if problem:
        return [problem]
    originals, out = Path(originals).resolve(), Path(out).resolve()
    for private in (originals, Path(state_dir).resolve()):
        if out.is_relative_to(private) or private.is_relative_to(out):
            return [f"{out}: output must be disjoint from the originals and review records"]
    exists = f"{out}: output already exists; choose a fresh directory"
    if os.path.lexists(out):
        return [exists]
    with staging_for(out) as staging:
        staging.mkdir()
        items, problems = _write_release(originals, state_dir, staging, manifest)
        if os.path.lexists(out):
            return [exists]
        os.rename(staging, out)
    if not items:
        problems.append(f"{out}: no session is left to publish; a release needs at least one")
    return problems


def _write_release(
    originals: Path, state_dir: Path, out: Path, manifest: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Write the sessions, speakers and, last, the manifest of the copy into ``out``.

    Returns the manifest items written and the problems met.
    """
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
            if errors := plan_problems(record, state, plan, intervals):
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
    return items, problems
