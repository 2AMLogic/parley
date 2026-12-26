"""Build a release from screened originals, add its card, licence and attribution, and gate it."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from release import gates, record
from release.gates import SCREENING
from release.notices import write_notices
from screening.apply import apply_release
from sources.check import source_problem
from sources.register import REGISTER_FILE, Register, RegisterError, Source, load_register

BUILD = "build"


@dataclass(frozen=True)
class Problem:
    """One problem a build found, with the step that found it.

    ``step`` is ``build`` for one that stopped the release before the gates ran, and otherwise
    the gate that found it, as ``release.gates.GATES`` names it.
    """

    step: str
    message: str


def build_release(
    originals: Path,
    state_dir: Path,
    out: Path,
    *,
    excluded: Path,
    root: Path,
    fills_dir: Path | None = None,
    sources: Sequence[str] = (),
    earlier: Sequence[Path] = (),
) -> list[Problem]:
    """Write to ``out`` the release built from ``originals``, unless a problem is found anywhere.

    ``originals``, ``state_dir`` and ``fills_dir`` are what ``screening apply`` and ``check``
    take: the private release, its review records and its saved fills. The release copy is made
    first, as ``apply`` makes it. Its dataset card, licence file and attribution file are added,
    and then every gate in ``release.gates`` runs on the result.

    ``excluded`` is the list of the speaker codes who withdrew, ``root`` the repository that
    holds ``sources.yml`` and the licence texts, ``sources`` the ids in the register that apply
    to this release, and ``earlier`` the published releases whose splits and test set it is
    checked against.

    The release is built beside ``out`` and moved there only when no gate finds a problem, so a
    build that fails leaves nothing at ``out``. Its pass record, the proof that every gate passed
    and what the release held then, is written beside it: ``<out>.passed.json``. Nothing is
    published. The problems come back in the order they were found.
    """
    shown = Path(out)
    if os.path.lexists(shown):
        return [Problem(BUILD, f"{shown}: already exists; choose a fresh directory")]
    originals, state_dir, out, root = (
        Path(one).resolve() for one in (originals, state_dir, out, root)
    )
    if any(out.is_relative_to(private) for private in (originals, state_dir)):
        return [Problem(BUILD, f"{shown}: must be outside the originals and the review records")]
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        holding = Path(tempfile.mkdtemp(prefix=f".{out.name}.", dir=out.parent))
    except OSError as error:
        return [Problem(BUILD, f"{shown.parent}: {error.strerror or error}")]
    staging = holding / "release"
    commit = record.commit_of(root)
    try:
        found = apply_release(originals, state_dir, staging)
        if found:
            return [Problem(SCREENING, problem) for problem in found]
        register_path = root / REGISTER_FILE
        if commit is not None:
            register_path = holding / REGISTER_FILE
            try:
                register_path.write_bytes(record.committed_input(root, commit, REGISTER_FILE))
            except (OSError, ValueError) as error:
                return [Problem(gates.SOURCES, str(error))]
        register = _register(register_path)
        refs = list(dict.fromkeys(sources))
        problems = [
            Problem(BUILD, problem)
            for problem in write_notices(staging, root, _accepted(register, refs), commit=commit)
        ]
        if problems:
            return problems
        found = gates.run(
            staging,
            originals=originals,
            state_dir=state_dir,
            fills_dir=fills_dir,
            root=root,
            register=register,
            register_path=register_path,
            sources=refs,
            earlier=earlier,
            excluded=excluded,
        )
        if found:
            return [Problem(gate, problem) for gate, problem in found]
        return _keep(staging, out, shown, commit)
    finally:
        shutil.rmtree(holding, ignore_errors=True)


def _keep(staging: Path, out: Path, shown: Path, commit: str | None) -> list[Problem]:
    """Move the release that passed to ``out``, with its pass record beside it.

    The record is written first, from the release while it is still out of the way: a build that
    cannot write it leaves nothing at ``out``, and a record on its own publishes nothing. It is
    kept outside the release because the screening gate refuses an unlisted file inside one.
    """
    passed = record.record_path(out)
    staged_record = record.record_path(staging)
    try:
        record.write(record.passed(staging, commit), staged_record)
        # A hard link installs the complete record only if its name is free. Owning that
        # name gives exactly one build the right to install this output directory.
        os.link(staged_record, passed)
    except FileExistsError:
        return [Problem(BUILD, f"{passed}: already exists; choose a fresh output and pass record")]
    except (OSError, ValueError) as error:
        return [Problem(BUILD, f"the pass record could not be written beside {shown}: {error}")]
    try:
        if os.path.lexists(out):
            raise FileExistsError("appeared during the build; choose a fresh directory")
        os.rename(staging, out)
    except OSError as error:
        passed.unlink(missing_ok=True)
        return [Problem(BUILD, f"{shown}: {error.strerror or error}")]
    return []


def _register(path: Path) -> Register | None:
    """The register at ``path``; the sources gate reports any read or validation errors."""
    try:
        return load_register(path)
    except RegisterError:
        return None


def _accepted(register: Register | None, refs: Sequence[str]) -> list[Source]:
    """The sources among ``refs`` that the register accepts; the sources gate reports the others."""
    if register is None:
        return []
    return [
        source
        for ref in refs
        if source_problem(register, ref) is None
        and (source := register.get(ref.strip())) is not None
    ]
