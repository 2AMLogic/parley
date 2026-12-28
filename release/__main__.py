"""Command line: assemble the private originals of a release, build a release from them, and
publish it only when asked.

``assemble`` reads the site's export; ``build`` keeps a release only when every gate passes;
``publish`` uploads a built release and tags the repository; ``check-card`` reads model cards.
"""

from __future__ import annotations

import argparse
import functools
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from release import assemble, publish, record, versioning, withdrawals
from release.build import Problem, build_release
from release.export import Export, ExportError, Transport
from release.gates import WITHDRAWALS


def slug(value: str) -> str:
    assemble.Release(value, "0.0.0", "2000-01-01")
    return value


def version(value: str) -> str:
    assemble.Release("parley", value, "2000-01-01")
    return value


def day(value: str) -> str:
    assemble.Release("parley", "0.0.0", value)
    return value


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _credential(
    args: argparse.Namespace,
    *,
    parser: argparse.ArgumentParser,
    token: str | None,
    transport: Transport | None,
) -> int:
    """Find the export credential, and assemble with it."""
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
    return _assemble(args, credential, transport)


def _assemble(args: argparse.Namespace, credential: str, transport: Transport | None) -> int:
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


def _report(problems: Sequence[Problem], tail: str = "") -> int:
    """Print each problem with the step that found it; ``tail`` says what was left undone."""
    for problem in problems:
        print(f"{problem.step}: {problem.message}", file=sys.stderr)
    print(f"{_count(len(problems), 'problem')} found{tail}", file=sys.stderr)
    return 1


def _build(args: argparse.Namespace) -> int:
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
        return _report(problems, f"; nothing is left at {args.out}")
    passed = record.record_path(args.out)
    print(f"OK: release built at {args.out}; its pass record is at {passed}; it is not published")
    return 0


def _publish(args: argparse.Namespace) -> int:
    host = publish.HuggingFace(os.environ.get(publish.TOKEN))
    problems, plan = publish.check(
        args.release, excluded=args.excluded, root=args.root, org=args.org, host=host
    )
    if problems:
        return _report(problems, "; nothing is uploaded or tagged")
    print(
        f"would upload {_count(len(plan.files), 'file')} "
        f"({sum(plan.sizes.values()):,} bytes) from {plan.release} to {plan.url}"
    )
    for path in sorted(plan.files):
        print(f"  {path}  {plan.sizes[path]:,} bytes  sha256 {plan.files[path]}")
    remote = publish.display_remote(args.remote)
    print(f"would reserve {plan.reservation_ref} on {remote} before uploading")
    print(f"would tag commit {plan.commit} as {plan.tag} and push it to {remote}")
    if not args.yes:
        print("DRY RUN: nothing is uploaded or tagged; run again with --yes to publish")
        return 0
    problems = publish.publish(plan, root=args.root, host=host, remote=args.remote)
    if problems:
        return _report(problems)
    print(f"OK: published at {plan.url}; tagged {plan.tag}")
    return 0


def _withdraw(args: argparse.Namespace) -> int:
    if problems := withdrawals.record(args.excluded, args.code):
        return _report([Problem(WITHDRAWALS, one) for one in problems], "; nothing is recorded")
    print(f"OK: {', '.join(args.code)} on the withdrawal list {args.excluded}")
    return 0


def _card_file_problems(path: Path) -> list[str]:
    try:
        card = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return [f"cannot be read: {error}"]
    return versioning.card_problems(card)


def _check_cards(args: argparse.Namespace) -> int:
    problems = [
        Problem("card", f"{path}: {problem}")
        for path in args.card
        for problem in _card_file_problems(path)
    ]
    if problems:
        return _report(problems)
    count = len(args.card)
    print(
        f"OK: {_count(count, 'model card')} name{'s' if count == 1 else ''} the dataset version "
        f"{'its' if count == 1 else 'their'} model was trained on"
    )
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    token: str | None = None,
    transport: Transport | None = None,
) -> int:
    """Run the command with ``argv``.

    ``token`` and ``transport`` stand in for what ``assemble`` reads otherwise: the credential from
    the environment or a file, and the export Worker over the network.
    """
    parser = argparse.ArgumentParser(
        prog="python -m release",
        description=(
            "Assemble the private originals of a release from the site's export, for screening; "
            "build a Parley dataset release from screened originals, and keep it only when every "
            "gate passes. `publish` uploads a built release and tags the repository, and only "
            "when it is asked to; `check-card` sees that model cards name the dataset version "
            "their model was trained on."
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
    assemble_.set_defaults(
        run=functools.partial(_credential, parser=parser, token=token, transport=transport)
    )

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
    build.set_defaults(run=_build)

    send = commands.add_parser(
        "publish",
        help="upload a release that passed every gate, and tag the repository with its version",
    )
    send.add_argument(
        "release", type=Path, help="the built release, with its pass record beside it"
    )
    send.add_argument(
        "--excluded",
        type=Path,
        required=True,
        help=(
            "the withdrawal list as it is now, one speaker code per line; a speaker who withdrew "
            "since the build stops the publish"
        ),
    )
    send.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="the repository to tag, at a commit the release was built from (default: the current "
        "directory)",
    )
    send.add_argument(
        "--org",
        default=publish.ORG,
        help=f"the organization on the host that holds the release (default: {publish.ORG})",
    )
    send.add_argument(
        "--remote",
        default="origin",
        help="the git remote the release tag is pushed to (default: origin)",
    )
    send.add_argument(
        "--yes",
        action="store_true",
        help="upload and tag; without it, the command only shows what it would do",
    )
    send.set_defaults(run=_publish)

    withdraw = commands.add_parser(
        "withdraw",
        help="add speaker codes to the withdrawal list, waiting for a public commit in progress",
    )
    withdraw.add_argument(
        "--excluded", type=Path, required=True, help="the withdrawal list, which must exist"
    )
    withdraw.add_argument("code", nargs="+", help="a speaker code, such as S0001")
    withdraw.set_defaults(run=_withdraw)

    check = commands.add_parser(
        "check-card",
        help="see that model cards name the dataset version their model was trained on",
    )
    check.add_argument(
        "card", type=Path, nargs="+", help="a model card, with its front matter at the top"
    )
    check.set_defaults(run=_check_cards)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
