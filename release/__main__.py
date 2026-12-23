"""Command line: build a dataset release and keep it only when every gate passes."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from release.build import build_release


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m release",
        description=(
            "Build a Parley dataset release from screened originals, and keep it only when every "
            "gate passes. Nothing is published."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)

    build = commands.add_parser(
        "build", help="write a release with its card, licence and attribution, and gate it"
    )
    build.add_argument("originals", type=Path, help="the private release directory")
    build.add_argument("--state", type=Path, required=True, help="the directory of review records")
    build.add_argument(
        "--fills",
        type=Path,
        help="the directory of saved fills, to see that none changed since screening",
    )
    build.add_argument(
        "--excluded",
        type=Path,
        required=True,
        help=(
            "the list of the speaker codes who withdrew, one speaker code per line; it may be empty"
        ),
    )
    build.add_argument(
        "--out", type=Path, required=True, help="where the release goes; it must not exist yet"
    )
    build.add_argument(
        "--source",
        dest="sources",
        action="append",
        metavar="ID",
        help="a source in sources.yml that applies to this release; repeatable",
    )
    build.add_argument(
        "--earlier",
        action="append",
        type=Path,
        metavar="RELEASE",
        help=(
            "a published release this one is checked against, by its directory or its manifest; "
            "repeatable"
        ),
    )
    build.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help=(
            "the repository, which holds sources.yml and the licence texts (default: the current "
            "directory)"
        ),
    )

    args = parser.parse_args(argv)
    problems = build_release(
        args.originals,
        args.state,
        args.out,
        fills_dir=args.fills,
        excluded=args.excluded,
        sources=args.sources or (),
        earlier=args.earlier or (),
        root=args.root,
    )
    if problems:
        for problem in problems:
            print(f"{problem.step}: {problem.message}", file=sys.stderr)
        print(
            f"{_count(len(problems), 'problem')} found; nothing is left at {args.out}",
            file=sys.stderr,
        )
        return 1
    print(f"OK: release built at {args.out}; it is not published")
    return 0


if __name__ == "__main__":
    sys.exit(main())
