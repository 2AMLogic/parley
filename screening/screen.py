"""Screen every text field of a session for personal data, and keep what was found in its record."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from screening.patterns import allowed_names, screen_text
from screening.records import read_manifest, session_records
from screening.state import (
    DROPPED,
    FIELDS,
    HOLD_ID,
    MASKED,
    Flag,
    Hold,
    Place,
    SessionState,
    StateError,
    digest,
    flag_id,
    hold_id,
    load_state,
    locked,
    now,
    save_state,
    state_path,
)
from sources.datafiles import DataFileError, read_documents


def load_fill(
    fills_dir: Path | None, session: dict[str, Any]
) -> tuple[dict[str, Any] | None, str | None]:
    """The filled card record saved for ``session``, or ``None`` and why it cannot be used."""
    if fills_dir is None:
        return None, "no directory of saved fills was given"
    path = Path(fills_dir) / f"{session['id']}.json"
    if not path.is_file():
        return None, f"{path.name} is not among the saved fills"
    try:
        documents = read_documents(path)
    except DataFileError as error:
        return None, f"{path.name}: {error}"
    kept = documents[0][1] if documents else None
    if not isinstance(kept, dict) or kept.get("card") != session.get("scenario_id"):
        return (
            None,
            f"{path.name} is not a fill of the session's scenario {session.get('scenario_id')!r}",
        )
    try:
        allowed_names(kept)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        return None, f"{path.name} does not hold a filled card record: {error}"
    return kept, None


def fill_digest(kept: dict[str, Any]) -> str:
    return digest(json.dumps(kept, sort_keys=True, ensure_ascii=False))


def screen_session(
    session: dict[str, Any],
    kept: dict[str, Any] | None = None,
    previous: SessionState | None = None,
    *,
    fill_problem: str | None = None,
    screened_at: str | None = None,
) -> SessionState:
    """Screen the transcript and the translation of every segment of ``session``.

    The name rule allows the names of ``kept``, the card record the session saved. Without it, the
    names are not screened and the record says so. A field whose text and fill are unchanged since
    ``previous`` keeps its flags and their dispositions; any other is screened afresh.

    A flag of a field screened afresh gets an id no flag of that field had before. The id a
    reviewer read in an earlier listing then names nothing, and never the match that took its
    place, so a decision made from that listing cannot settle a match the reviewer did not see.

    A mask or a drop is a decision about speech at one place in the recording. It stays with its
    flag only while the segment keeps the track and interval it was screened with. Where an edit
    took such a decision from its segment, it is held for a reviewer: see ``held``.
    """
    sid = session["id"]
    names = allowed_names(kept) if kept else frozenset()
    fill = fill_digest(kept) if kept else None
    same_fill = previous is not None and previous.fill == fill
    state = SessionState(
        session=sid,
        screened_at=screened_at or now(),
        exclusion=previous.excluded if previous else None,
        fill=fill,
        fill_problem=None if kept else fill_problem or "the saved fill is unavailable",
        id_prefix=previous.id_prefix if previous else "",
        issued={
            segment: dict(by_field)
            for segment, by_field in (previous.issued.items() if previous else ())
        },
    )
    for segment in session["segments"]:
        state.fields[segment["id"]] = {}
        place = Place(segment["track"], float(segment["start"]), float(segment["end"]))
        state.places[segment["id"]] = place
        in_place = previous is not None and previous.places.get(segment["id"]) == place
        for field_name in FIELDS:
            text = segment[field_name]["text"]
            state.fields[segment["id"]][field_name] = digest(text)
            unchanged = (
                same_fill
                and previous.fields.get(segment["id"], {}).get(field_name)
                == state.fields[segment["id"]][field_name]
            )
            if unchanged:
                for flag in previous.flags_of(segment["id"], field_name):
                    reopened = not in_place and flag.disposition in (MASKED, DROPPED)
                    state.flags.append(
                        replace(flag, disposition=None, by=None, at=None)
                        if reopened
                        else replace(flag)
                    )
            else:
                state.flags += [
                    Flag(
                        flag_id(
                            sid,
                            segment["id"],
                            field_name,
                            state.next_index(segment["id"], field_name),
                            state.id_prefix,
                        ),
                        segment["id"],
                        field_name,
                        found.start,
                        found.end,
                        found.category,
                    )
                    for found in screen_text(text, names)
                ]
    if previous is not None:
        state.partners = {
            key: value
            for key, value in previous.partners.items()
            if key in state.places and previous.places.get(key) == state.places[key]
        }
        state.holds = held(previous, state)
    return state


def held(previous: SessionState, state: SessionState) -> list[Hold]:
    """The masks and drops of ``previous`` that the flags of ``state`` no longer carry.

    A decision is carried while its segment is where it was screened and a flag of it still has
    the decision. Otherwise the segment was removed, moved, or screened afresh, and the recording
    still contains the speech. Keep its reviewed intervals even while a later mask or drop
    covers them, so changing that replacement can reopen the hold.
    """
    holds = [replace(hold) for hold in previous.holds]
    taken = [HOLD_ID.match(hold.id) for hold in holds]
    for segment in sorted({flag.segment for flag in previous.flags}):
        decision = previous.decision(segment)
        place = previous.places.get(segment)
        if decision is None:
            continue
        in_place = place is not None and place == state.places.get(segment)
        carried = state.decision(segment)
        if in_place and (carried == DROPPED or carried == decision == MASKED):
            continue
        index = max((int(m[3]) for m in taken if m[2] == segment), default=-1) + 1
        holds.append(
            Hold(
                hold_id(state.session, segment, index),
                segment,
                decision,
                place,
                previous.partners.get(segment),
            )
        )
    return holds


def screen_release(
    originals: Path, state_dir: Path, fills_dir: Path | None = None, only: Sequence[str] = ()
) -> list[str]:
    """Screen every session of the release at ``originals`` into ``state_dir``; the problems found.

    A record that cannot be read is reported and takes no further part. Each session's record is
    written as the screen goes, so a later problem loses nothing. A session's review record is
    read, screened against and replaced under its lock, so a decision recorded while the screen
    runs is either carried into the new record or made on it.
    """
    manifest, problem = read_manifest(originals)
    if problem:
        return [problem]
    problems = []
    for sid, record, problem in session_records(originals, manifest):
        if problem:
            problems.append(problem)
            continue
        if only and sid not in only:
            continue
        kept, fill_problem = load_fill(fills_dir, record)
        path = state_path(state_dir, sid)
        try:
            with locked(path):
                previous = load_state(path) if path.is_file() else None
                state = screen_session(record, kept, previous, fill_problem=fill_problem)
                save_state(state, path)
        except StateError as error:
            problems.append(f"{path}: {error}")
    return problems
