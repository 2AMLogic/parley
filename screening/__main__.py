"""Command line: screen a release, list and resolve flags, apply decisions, check a release."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from screening.patterns import CATEGORIES
from screening.records import read_manifest, session_records
from screening.screen import screen_release
from screening.state import (
    DISPOSITIONS,
    DROPPED,
    EXCLUDED,
    HOLD_DISPOSITIONS,
    HOLD_ID,
    INTERVAL,
    MASKED,
    NO_PICKUP,
    OFFSET,
    REVIEWER_CODE,
    Exclusion,
    Flag,
    Partner,
    SessionState,
    StateError,
    digest,
    load_state,
    locked,
    now,
    parse_flag_id,
    save_state,
    state_path,
    to_json,
)

FLAG_ID_HELP = (
    "a flag id as list prints it, SE0001/SG0001/transcript#0, or a held decision, "
    "SE0001/SG0001/audio#0"
)


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _reviewer(value: str) -> str:
    if not REVIEWER_CODE.match(value):
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a reviewer code; write R followed by four digits"
        )
    return value


def _report(problems: Sequence[str], ok: str) -> int:
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        print(f"{_count(len(problems), 'problem')} found", file=sys.stderr)
        return 1
    print(ok)
    return 0


def _states(
    state_dir: Path, only: Sequence[str] | None
) -> list[tuple[str, SessionState | None, str | None]]:
    """``(id, record, problem)`` for the review records in ``state_dir``, in id order."""
    found = []
    for path in sorted(Path(state_dir).glob("*.json")):
        if only and path.stem not in only:
            continue
        try:
            found.append((path.stem, load_state(path), None))
        except StateError as error:
            found.append((path.stem, None, str(error)))
    return found


def _shown(flag: Flag, record: dict[str, Any] | None, state: SessionState) -> str:
    """The matched text in quotes, read from the record that was screened."""
    if record is None:
        return f"(characters {flag.start} to {flag.end})"
    segment = next((s for s in record["segments"] if s["id"] == flag.segment), None)
    if segment is None:
        return "(the segment is gone from the record)"
    text = segment[flag.field]["text"]
    if state.fields.get(flag.segment, {}).get(flag.field) != digest(text):
        return "(the text changed since screening)"
    return json.dumps(text[flag.start : flag.end], ensure_ascii=False)


def _list(args: argparse.Namespace) -> int:
    records: dict[str, dict[str, Any]] = {}
    if args.originals is not None:
        manifest, problem = read_manifest(args.originals)
        if problem:
            return _report([problem], "")
        records = {
            sid: record for sid, record, _ in session_records(args.originals, manifest) if record
        }
    states = _states(args.state, args.session)
    if args.json:
        print(
            json.dumps(
                {sid: to_json(state) for sid, state, _ in states if state},
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0
    lines = []
    for sid, state, problem in states:
        if state is None:
            lines.append(f"{sid}: {problem}")
            continue
        intervals = None
        if sid in records and (state.partners or state.holds) and not state.excluded:
            from screening.audio import interval_problems

            intervals = interval_problems(args.originals, records[sid], state)
        unresolved = {flag.id: why for flag, why in state.unresolved(intervals)}
        outstanding = {hold.id: why for hold, why in state.outstanding(intervals)}
        if state.excluded:
            lines.append(f"{sid}  excluded by {state.excluded.by} at {state.excluded.at}")
        elif state.fill is None:
            lines.append(f"{sid}  PENDING: names were not screened: {state.fill_problem}")
        else:
            held = f", {_count(len(outstanding), 'unsettled held decision')}" if state.holds else ""
            lines.append(
                f"{sid}  screened {state.screened_at}  {_count(len(state.flags), 'flag')}, "
                f"{_count(len(unresolved), 'unresolved flag')}{held}"
            )
        if sid in records and not state.excluded:
            lines += [
                f"  {sid}/{segment}: {why}; screen it again"
                for segment, why in state.moved(records[sid]).items()
            ]
        for flag in state.flags:
            reason = unresolved.get(flag.id)
            if args.open and reason is None:
                continue
            status = flag.disposition or "open"
            note = f"  [{reason}]" if reason and reason != f"open flag ({flag.category})" else ""
            lines.append(
                f"  {flag.id}  {flag.category:<9} {status:<9} "
                f"{_shown(flag, records.get(sid), state)}{note}"
            )
        for hold in state.holds:
            reason = outstanding.get(hold.id)
            if args.open and reason is None:
                continue
            status = hold.disposition or ("open" if reason else "covered")
            note = f"  [{reason}]" if reason and hold.disposition else ""
            lines.append(f"  {hold.id}  {'audio':<9} {status:<9} {hold}{note}")
    print("\n".join(lines))
    return 0


def _partner(args: argparse.Namespace, stamp: str) -> Partner | str:
    """What the reviewer said of the other track, or why it cannot be recorded."""
    if args.partner == NO_PICKUP:
        return Partner(NO_PICKUP, args.reviewer, stamp)
    if isinstance(args.partner, float):
        if not math.isfinite(args.partner):
            return f"{args.flag}: the offset must be finite"
        return Partner(OFFSET, args.reviewer, stamp, offset=args.partner)
    start, end = args.partner
    if not (0 <= start < end and math.isfinite(end)):
        return f"{args.flag}: the interval's end must come after its start"
    return Partner(INTERVAL, args.reviewer, stamp, start=start, end=end)


def _resolve(args: argparse.Namespace) -> int:
    held = HOLD_ID.match(args.flag)
    if args.disposition == EXCLUDED and re.fullmatch(r"SE[0-9]{4}", args.flag):
        session = args.flag
        segment = None
    elif held:
        session, segment = held[1], held[2]
    else:
        try:
            session, segment, _, _ = parse_flag_id(args.flag)
        except ValueError as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
    path = state_path(args.state, session)
    try:
        if not path.is_file():
            # Nothing to decide on. Reading says why, and unlike taking the lock creates nothing.
            load_state(path)
        with locked(path):
            return _decide(args, path, segment)
    except StateError as error:
        return _report([str(error)], "")


def _decide(args: argparse.Namespace, path: Path, segment: str | None) -> int:
    """Record the decision of ``args`` in the review record at ``path``, whose lock is held.

    The record is read here, under the lock, so the decision is made on the flags as they now
    are: a decision another command recorded a moment ago is kept, and an id from a listing made
    before the last screen names no flag.
    """
    state = load_state(path)
    flag = next((f for f in state.flags if f.id == args.flag), None)
    hold = next((h for h in state.holds if h.id == args.flag), None)
    if segment is not None and flag is None and hold is None:
        if state.replaced(args.flag):
            return _report(
                [
                    f"{args.flag}: no such flag in {path} any more: its field was screened "
                    "afresh since this id was listed, and a match found there now has another "
                    "id. Nothing was decided; list the flags again"
                ],
                "",
            )
        return _report([f"{args.flag}: no such flag in {path}"], "")
    if args.partner is not None and args.disposition not in (MASKED, DROPPED):
        return _report([f"{args.flag}: the other track matters only for a mask or a drop"], "")
    if hold is not None and args.disposition not in HOLD_DISPOSITIONS:
        return _report(
            [
                f"{args.flag}: its segment is not where the decision was made, so the speech "
                "can be silenced but not cut; settle it as masked, cleared or excluded"
            ],
            "",
        )
    if hold is not None and args.disposition == MASKED and hold.place is None:
        return _report(
            [
                f"{args.flag}: no interval was recorded for it, so there is nothing to silence; "
                "clear it once the speech is dealt with, or exclude the recording"
            ],
            "",
        )
    stamp = now()
    if args.partner is not None:
        partner = _partner(args, stamp)
        if isinstance(partner, str):
            return _report([partner], "")
        if hold is not None:
            hold.partner = partner
        else:
            state.partners[segment] = partner
    if args.disposition == EXCLUDED and not state.excluded:
        state.exclusion = Exclusion(args.reviewer, stamp)
    for decided in (flag, hold):
        if decided is not None:
            decided.disposition, decided.by, decided.at = args.disposition, args.reviewer, stamp
    save_state(state, path)
    print(f"OK: {args.flag} {args.disposition} by {args.reviewer}")
    partner = hold.partner if hold is not None else state.partners.get(segment)
    if args.disposition in (MASKED, DROPPED) and partner is None:
        print(
            "note: where the speech sits on the other track is not established, so the flag stays "
            "unresolved; resolve it again with --partner-none, --partner-offset or "
            "--partner-interval",
            file=sys.stderr,
        )
    elif args.disposition in (MASKED, DROPPED) and partner.mode != NO_PICKUP:
        print(
            "The interval must fit the recorded audio. Verify with list --open --originals "
            "or apply.",
            file=sys.stderr,
        )
    return 0


def _screen(args: argparse.Namespace) -> int:
    problems = screen_release(args.originals, args.state, args.fills, args.session)
    if problems:
        return _report(problems, "")
    lines = []
    for sid, state, _ in _states(args.state, args.session):
        by_category = {category: 0 for category in CATEGORIES}
        for flag in state.flags:
            by_category[flag.category] += 1
        counted = ", ".join(_count(n, c) for c, n in by_category.items() if n) or "no flags"
        where = (
            "names allowed from the saved fill"
            if state.fill
            else f"names not screened: {state.fill_problem}"
        )
        lines.append(f"{sid}: {counted}; {where}")
    print("\n".join(lines) or f"OK: nothing to screen in {args.originals}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m screening",
        description=(
            "Screen a release for personal data, review the flags privately, and check a release."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)

    screen = commands.add_parser(
        "screen", help="screen every session of a release into its review records"
    )
    screen.add_argument(
        "originals",
        type=Path,
        help="the release directory to screen; its text is read, its audio is not",
    )
    screen.add_argument(
        "--state",
        type=Path,
        required=True,
        help="where the review records are kept; keep it private",
    )
    screen.add_argument(
        "--fills",
        type=Path,
        help="the saved fill of each session, <session id>.json, in one directory",
    )
    screen.add_argument("--session", action="append", help="screen only this session; repeatable")

    lister = commands.add_parser("list", help="list flags and their dispositions")
    lister.add_argument("--state", type=Path, required=True, help="the directory of review records")
    lister.add_argument(
        "--originals", type=Path, help="the release directory, to show each flag's text"
    )
    lister.add_argument("--session", action="append", help="list only this session; repeatable")
    lister.add_argument(
        "--open",
        action="store_true",
        help="list only unresolved flags and unsettled held decisions",
    )
    lister.add_argument("--json", action="store_true", help="print the review records as JSON")

    resolve = commands.add_parser(
        "resolve", help="record a reviewer's decision on one flag or one held decision"
    )
    resolve.add_argument("flag", help=FLAG_ID_HELP + ", or a session id to exclude the recording")
    resolve.add_argument(
        "--as", dest="disposition", choices=DISPOSITIONS, required=True, help="the decision"
    )
    resolve.add_argument(
        "--reviewer", type=_reviewer, required=True, help="the reviewer's code, such as R0007"
    )
    resolve.add_argument(
        "--state", type=Path, required=True, help="the directory of review records"
    )
    partner = resolve.add_mutually_exclusive_group()
    partner.add_argument(
        "--partner-none",
        dest="partner",
        action="store_const",
        const=NO_PICKUP,
        help="the other track cannot hold this speech",
    )
    partner.add_argument(
        "--partner-offset",
        dest="partner",
        type=float,
        metavar="SECONDS",
        help="on the other track the speech sits this many seconds later than on its own",
    )
    partner.add_argument(
        "--partner-interval",
        dest="partner",
        type=float,
        nargs=2,
        metavar=("START", "END"),
        help="a verified interval of the speech on the other track",
    )

    apply = commands.add_parser(
        "apply", help="write a release copy with every recorded decision applied"
    )
    apply.add_argument("originals", type=Path, help="the private release directory")
    apply.add_argument("--state", type=Path, required=True, help="the directory of review records")
    apply.add_argument("--out", type=Path, required=True, help="where to write the release copy")

    check = commands.add_parser("check", help="fail if a release copy may not go out")
    check.add_argument("candidate", type=Path, help="the release copy to check")
    check.add_argument(
        "--originals", type=Path, required=True, help="the private release it was built from"
    )
    check.add_argument("--state", type=Path, required=True, help="the directory of review records")
    check.add_argument(
        "--fills",
        type=Path,
        help="the directory of saved fills, to see that none changed since screening",
    )

    args = parser.parse_args(argv)
    if args.command == "screen":
        return _screen(args)
    if args.command == "list":
        return _list(args)
    if args.command == "resolve":
        return _resolve(args)
    if args.command == "apply":
        from screening.apply import apply_release

        return _report(
            apply_release(args.originals, args.state, args.out),
            f"OK: release copy written to {args.out}",
        )
    from screening.release import check_release

    problems = check_release(args.candidate, args.originals, args.state, args.fills)
    return _report(problems, f"OK: {args.candidate} may be released")


if __name__ == "__main__":
    sys.exit(main())
