"""The licence gate: training configs and dataset manifests may name only accepted sources."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sources.datafiles import DATA_SUFFIXES, DataFileError, read_documents
from sources.register import (
    ACCEPTED,
    REGISTER_FILE,
    REJECTED,
    Register,
    RegisterError,
    load_register,
)

TRAINING_DIR = "training"
MANIFEST_STEM = "manifest"
SOURCE_KEYS = ("source", "sources")
SKIP_DIRS = frozenset({"node_modules", "tests"})


@dataclass(frozen=True)
class GateResult:
    """What the gate read: every file it checked, and every problem it found."""

    files: list[Path]
    problems: list[str]


def _scan_directory(name: str) -> bool:
    return not name.startswith(".") and name not in SKIP_DIRS


def _data_files(directory: Path) -> list[Path]:
    """Every YAML or JSON file below ``directory``, in name order.

    Hidden directories and those in ``SKIP_DIRS`` are not entered.
    """
    found = []
    for current, dirnames, filenames in os.walk(directory):
        dirnames[:] = sorted(d for d in dirnames if _scan_directory(d))
        found.extend(
            Path(current, name) for name in sorted(filenames) if Path(name).suffix in DATA_SUFFIXES
        )
    return found


def is_repository_input(relative: Path) -> bool:
    """Whether the source gate reads this repository-relative path in a checkout or Git tree."""
    return (
        relative.suffix in DATA_SUFFIXES
        and (relative.parts[0] == TRAINING_DIR or relative.stem == MANIFEST_STEM)
        and all(_scan_directory(name) for name in relative.parts[:-1])
    )


def find_data_files(root: Path) -> list[Path]:
    """Training configs and dataset manifests, as paths under ``root``.

    Training configs are every YAML or JSON file under ``training/``. Dataset manifests are
    files named ``manifest`` with one of those extensions.
    """
    relative_paths = (path.relative_to(root) for path in _data_files(root))
    return [path for path in relative_paths if is_repository_input(path)]


def named_sources(document: Any, where: str = "$") -> Iterator[tuple[str, Any]]:
    """Every value under a ``source`` or ``sources`` key, wherever it sits in the document.

    Each comes with a path to it, such as ``$.items[2].source``.
    """
    if isinstance(document, Mapping):
        for key, value in document.items():
            at = f"{where}.{key}"
            if key in SOURCE_KEYS:
                if isinstance(value, list):
                    for index, element in enumerate(value):
                        yield f"{at}[{index}]", element
                else:
                    yield at, value
            else:
                yield from named_sources(value, at)
    elif isinstance(document, list):
        for index, element in enumerate(document):
            yield from named_sources(element, f"{where}[{index}]")


def source_problem(register: Register, ref: Any) -> str | None:
    """Why the register does not accept ``ref`` as a source id; ``None`` when it does.

    ``ref`` is trimmed before the lookup, so a padded id names its source. The gate and every
    loader that judges ids one at a time take their wording from here.
    """
    if not isinstance(ref, str) or not ref.strip():
        return f"must name a source id from {REGISTER_FILE} as text, not {ref!r}"
    ref = ref.strip()
    source = register.get(ref)
    if source is None:
        return f"{ref!r} is not listed in {REGISTER_FILE}"
    if source.status == ACCEPTED:
        return None
    if source.status == REJECTED:
        return f"{ref!r} is rejected in {REGISTER_FILE}: {source.rejected_reason}"
    return f"{ref!r} is pending in {REGISTER_FILE}, not accepted: it needs an operator ruling"


def check_documents(
    documents: Iterable[tuple[str, Any]], register: Register, *, label: str
) -> list[str]:
    """Problems in the documents a caller has already read from the file it calls ``label``.

    ``documents`` is what ``read_documents`` returned, so each problem names the document's place
    and the path to the reference in it, such as ``line 3: $.items[2].source``.
    """
    problems = []
    for where, document in documents:
        for at, ref in named_sources(document):
            problem = source_problem(register, ref)
            if problem is not None:
                place = f"{where}: {at}" if where else at
                problems.append(f"{label}: {place}: {problem}")
    return problems


def check_file(path: Path, register: Register, *, label: str | None = None) -> list[str]:
    """Problems in one data file.

    A file that cannot be read is a problem, and so is any source the register does not accept.
    """
    label = str(path) if label is None else label
    try:
        documents = read_documents(path)
    except DataFileError as error:
        return [f"{label}: {error}"]
    return check_documents(documents, register, label=label)


def _label(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def check(root: Path, extra_paths: Sequence[Path] = ()) -> GateResult:
    """Check the repository and extra paths against its register."""
    try:
        register = load_register(root / REGISTER_FILE)
    except RegisterError as error:
        return GateResult([], [f"{REGISTER_FILE}: {problem}" for problem in error.errors])

    relative_paths = find_data_files(root)
    files = [root / relative for relative in relative_paths]
    problems = [
        problem
        for relative, path in zip(relative_paths, files, strict=True)
        for problem in check_file(path, register, label=str(relative))
    ]
    seen = {path.resolve() for path in files}

    for extra in extra_paths:
        if not extra.exists():
            problems.append(f"{extra}: not found")
            continue
        if extra.is_file() and extra.suffix not in DATA_SUFFIXES:
            problems.append(f"{extra}: not a YAML or JSON file, so it cannot be read")
            continue
        found = [extra] if extra.is_file() else _data_files(extra)
        for path in found:
            if path.resolve() in seen:
                continue
            seen.add(path.resolve())
            files.append(path)
            problems.extend(check_file(path, register, label=_label(path, root)))

    return GateResult(files, problems)


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m sources.check",
        description=(
            f"Fail when a training config or dataset manifest names a source that {REGISTER_FILE} "
            "does not accept."
        ),
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help=f"directory that holds {REGISTER_FILE} (default: the current directory)",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="extra files or directories to check, whatever their names",
    )
    args = parser.parse_args(argv)

    root = Path(os.path.abspath(args.root))
    if not (root / REGISTER_FILE).is_file():
        print(f"{REGISTER_FILE}: not found in {root}", file=sys.stderr)
        return 2

    result = check(root, args.paths)
    if result.problems:
        for problem in result.problems:
            print(problem, file=sys.stderr)
        print(f"{_count(len(result.problems), 'problem')} found", file=sys.stderr)
        return 1

    print(f"OK: {_count(len(result.files), 'file')} checked against {REGISTER_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
