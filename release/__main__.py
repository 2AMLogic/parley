"""Command line: assemble the private originals of a release from the site's export."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from release import assemble
from release.export import Export, ExportError, Transport


def slug(value: str) -> str:
    assemble.Release(value, "0.0.0", "2000-01-01")
    return value


def version(value: str) -> str:
    assemble.Release("parley", value, "2000-01-01")
    return value


def day(value: str) -> str:
    assemble.Release("parley", "0.0.0", value)
    return value


def main(
    argv: Sequence[str] | None = None,
    *,
    token: str | None = None,
    transport: Transport | None = None,
) -> int:
    """Run the command with ``argv``.

    ``token`` and ``transport`` stand in for what the command reads otherwise: the credential from
    the environment or a file, and the export Worker over the network.
    """
    parser = argparse.ArgumentParser(
        prog="python -m release",
        description=(
            "Assemble the private originals of a release from the site's export, for screening. "
            "Nothing here publishes."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    assemble_ = commands.add_parser(
        "assemble", help="write the originals of a release from what the export Worker serves"
    )
    assemble_.add_argument(
        "endpoint", help="the origin of the export Worker, such as https://export.parleyproject.org"
    )
    assemble_.add_argument("--name", required=True, type=slug, help="the name of the release")
    assemble_.add_argument(
        "--version", required=True, type=version, help="the version of the release, such as 0.1.0"
    )
    assemble_.add_argument("--date", required=True, type=day, help="the day of the release")
    assemble_.add_argument(
        "--out",
        required=True,
        type=Path,
        help="the originals directory; it must be new or empty",
    )
    assemble_.add_argument(
        "--fills",
        required=True,
        type=Path,
        help="where each session's card fill goes, as <session id>.json; outside the originals",
    )
    assemble_.add_argument(
        "--token-file",
        type=Path,
        help="a file holding EXPORT_TOKEN, when the variable of that name is not set",
    )
    args = parser.parse_args(argv)

    credential = (token or os.environ.get("EXPORT_TOKEN") or "").strip()
    if not credential and args.token_file:
        try:
            credential = args.token_file.read_text(encoding="utf-8").strip()
        except OSError as error:
            parser.error(f"cannot read {args.token_file}: {error.strerror}")
    if not credential:
        parser.error(
            "set EXPORT_TOKEN to the export Worker's credential, or name a file with --token-file"
        )

    try:
        assemble.check_directories(args.out, args.fills)
        report = assemble.collect(Export(args.endpoint, credential, transport))
    except (assemble.Refused, ExportError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for outcome in report.outcomes:
        print(assemble.line(outcome))
    if not report.written:
        print("No session is left to assemble; nothing is written", file=sys.stderr)
        return 1
    try:
        assemble.write(
            report, args.out, args.fills, assemble.Release(args.name, args.version, args.date)
        )
    except (assemble.Refused, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    speakers = {speaker["code"] for session in report.written for speaker in session.speakers}
    print(
        f"{_count(len(report.written), 'session')} and {_count(len(speakers), 'speaker record')} "
        f"written to {args.out}; fills in {args.fills}"
    )
    return 0


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


if __name__ == "__main__":
    sys.exit(main())
