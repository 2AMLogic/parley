"""Command line for cue cards: validate them, fill one, show a role's half, prepare a session."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scenarios.card import CARDS_DIR, ROLES, CardError, load_card, load_cards, read_cards
from scenarios.details import fill, record
from scenarios.preview import DEFAULT_OUT, build
from scenarios.view import UncheckedCardError, half

INDEX = "index.html"


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _day(value: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a day written as 2026-12-22") from None


def _seed(value: str | None) -> int:
    return random.SystemRandom().randrange(2**31) if value is None else value


def _card(name: str) -> dict[str, Any]:
    """The card called ``name``: the id of a committed card, or the path of a card file."""
    path = Path(name)
    if path.is_file():
        return load_card(path)
    cards = load_cards()
    for card in cards:
        if card["id"] == name:
            return card
    raise CardError([f"no card with id {name!r} among {_count(len(cards), 'card')}"])


def _fill_options(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--seed",
        type=int,
        required=True,
        help="seed of the fill: the same seed gives the same details",
    )
    command.add_argument(
        "--today", type=_day, help="the day dates are counted from (default: today)"
    )


def _print(document: Any) -> None:
    print(json.dumps(document, indent=2, ensure_ascii=False))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scenarios",
        description=(
            "Check cue cards, fill one with invented details, show a half, prepare a session "
            "or build the preview."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser(
        "validate", help="check cards against card.schema.json and the format's rules"
    )
    validate.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="card files or directories of cards (default: the committed cards)",
    )

    fill_one = commands.add_parser("fill", help="print the invented details of one card as JSON")
    fill_one.add_argument("card", help="a card id or a card file")
    _fill_options(fill_one)

    show = commands.add_parser("half", help="print one role's half of a filled card as JSON")
    show.add_argument("card", help="a card id or a card file")
    show.add_argument("--role", choices=ROLES, required=True)
    _fill_options(show)
    show.add_argument(
        "--allow-unchecked",
        action="store_true",
        help="show a draft or an example card, which a recorded session never uses",
    )

    session = commands.add_parser(
        "session", help="print one fill of a card with both roles' halves, as one JSON document"
    )
    session.add_argument("card", help="a card id or a card file")
    _fill_options(session)
    session.add_argument(
        "--allow-unchecked",
        action="store_true",
        help="use a draft or an example card, which a recorded session never uses",
    )

    preview = commands.add_parser("preview", help="build the static preview of the committed cards")
    preview.add_argument(
        "--out", type=Path, default=DEFAULT_OUT, help=f"where to write it (default: {DEFAULT_OUT})"
    )
    preview.add_argument("--seed", type=int, help="seed of the fill (default: a new one each time)")
    preview.add_argument(
        "--today", type=_day, help="the day dates are counted from (default: today)"
    )

    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            cards = read_cards(args.paths or [CARDS_DIR])
            print(f"OK: {_count(len(cards), 'card')} checked against card.schema.json")
        elif args.command == "fill":
            card = _card(args.card)
            _print(record(fill(card, seed=args.seed, today=args.today)))
        elif args.command == "half":
            card = _card(args.card)
            _print(
                half(
                    card,
                    fill(card, seed=args.seed, today=args.today),
                    args.role,
                    allow_unchecked=args.allow_unchecked,
                )
            )
        elif args.command == "session":
            card = _card(args.card)
            filled = fill(card, seed=args.seed, today=args.today)
            _print(
                {
                    "card": card["id"],
                    "version": card["version"],
                    "status": card["status"],
                    "languages": {role: spec["language"] for role, spec in card["roles"].items()},
                    "fill": record(filled),
                    "halves": {
                        role: half(card, filled, role, allow_unchecked=args.allow_unchecked)
                        for role in ROLES
                    },
                }
            )
        elif args.command == "preview":
            seed = _seed(args.seed)
            written = build(load_cards(), args.out, seed=seed, today=args.today)
            print(
                f"OK: {_count(len(written), 'file')} written to {args.out} with fill seed {seed}; "
                f"open {args.out / INDEX}"
            )
    except CardError as error:
        for problem in error.problems:
            print(problem, file=sys.stderr)
        print(f"{_count(len(error.problems), 'problem')} found", file=sys.stderr)
        return 1
    except UncheckedCardError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
