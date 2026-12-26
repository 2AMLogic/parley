"""The pass record: the proof that a built release passed every gate.

The build writes it beside a release it kept, and the publish step reads it before anything is
sent. It holds the SHA-256 of every file of the release, so a release that lost, gained or changed
a file after the gates passed is refused. It sits outside the release because the screening gate
refuses an unlisted file inside one. It is not a signature: it shows that a release is the one the
build kept, and says nothing about who kept it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from release import versioning
from release.gates import GATES
from screening.records import read_manifest
from sources.check import is_repository_input
from sources.register import REGISTER_FILE

FORMAT = "parley-release"
# Version 3 also binds the source gate's configs and manifests to the recorded commit.
VERSION = 3
PASSED = ".passed.json"
CHUNK = 1 << 20


def record_path(release: Path) -> Path:
    """Where the pass record of the release at ``release`` sits: beside it, named after it."""
    release = Path(release).resolve()
    return release.parent / (release.name + PASSED)


def digests(release: Path) -> tuple[dict[str, str], list[str]]:
    """The SHA-256 of every file under ``release``, by its path from the release's root, and what
    could not be read that way.

    A link, and anything else under the release that is neither a file nor a directory, is
    reported: a release holds files only.
    """
    release = Path(release)
    files, problems = {}, []
    for path in sorted(release.rglob("*")):
        where = path.relative_to(release).as_posix()
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            problems.append(f"{where}: is not a file; a release holds files only")
        elif path.is_file():
            try:
                files[where] = sha256(path)
            except OSError as error:
                problems.append(f"{where}: cannot be read: {error}")
    return files, problems


def digest_of(files: dict[str, str]) -> str:
    """One digest for a whole file list: of each path with its file's digest, in order."""
    listing = "".join(f"{path}\t{digest}\n" for path, digest in sorted(files.items()))
    return hashlib.sha256(listing.encode("utf-8")).hexdigest()


def passed(release: Path, commit: str | None) -> dict[str, Any]:
    """The pass record of the release at ``release``, built from ``commit``, whose gates all
    passed."""
    manifest, problem = read_manifest(release)
    if problem:
        raise ValueError(problem)
    files, found = digests(release)
    if found:
        raise ValueError("; ".join(found))
    return {
        "format": FORMAT,
        "version": VERSION,
        "release": {key: manifest.get(key) for key in ("name", "version", "date", "licence")},
        "commit": commit,
        "gates": list(GATES),
        "digest": digest_of(files),
        "files": files,
    }


def commit_of(root: Path) -> str | None:
    """The commit at ``root``, if Git can resolve it locally."""
    try:
        result = _local_git(root, "rev-parse", "--verify", "HEAD^{commit}")
    except OSError:
        return None
    return result.stdout.decode("ascii").strip() if result.returncode == 0 else None


def committed_input(root: Path, commit: str, path: str) -> bytes:
    """Read a regular file from the pinned build commit without fetching missing objects."""
    entry = _local_git(root, "--literal-pathspecs", "ls-tree", commit, "--", path)
    if entry.returncode:
        raise ValueError(f"{path}: cannot read the tree entry from build commit {commit}")
    return _blob(root, commit, path, entry.stdout.partition(b"\t")[0])


def _blob(root: Path, commit: str, path: str, entry: bytes) -> bytes:
    if not entry.startswith((b"100644 blob ", b"100755 blob ")):
        raise ValueError(f"{path}: expected a regular file in build commit {commit}")
    oid = entry.split()[2].decode("ascii")
    blob = _local_git(root, "cat-file", "blob", oid)
    if blob.returncode:
        raise ValueError(f"{path}: cannot read the file from build commit {commit}")
    return blob.stdout


def copy_source_inputs(root: Path, commit: str, destination: Path) -> None:
    """Materialize just the source gate's inputs, including paths deleted in the working tree."""
    tree = _local_git(root, "ls-tree", "-rz", commit, "--", ".")
    if tree.returncode:
        raise ValueError(f"cannot list source gate inputs from build commit {commit}")
    destination.mkdir()
    for entry in tree.stdout.split(b"\0"):
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        path = Path(os.fsdecode(name))
        if path == Path(REGISTER_FILE) or is_repository_input(path):
            target = destination / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(_blob(root, commit, str(path), metadata))


def _local_git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    env = {
        **os.environ,
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_NO_REPLACE_OBJECTS": "1",
    }
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, env=env)


def write(record: dict[str, Any], path: Path) -> None:
    Path(path).write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """The record at ``path``, or why there is none to read."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return (
            None,
            f"{path}: no pass record; publish only a release that `python -m release build` kept",
        )
    except (OSError, UnicodeDecodeError) as error:
        return None, f"{path}: cannot be read: {error}"
    try:
        record = json.loads(text)
    except ValueError:
        return None, f"{path}: is not JSON, so it is no pass record"
    if not isinstance(record, dict) or record.get("format") != FORMAT:
        return None, f"{path}: is not the pass record of a release"
    if record.get("version") != VERSION:
        return (
            None,
            f"{path}: pass record version {record.get('version')!r}; rebuild for version {VERSION}",
        )
    return record, None


def record_problems(record: dict[str, Any]) -> list[str]:
    """Why a pass record vouches for no release this code would publish.

    The gates of a build are those its code ran at the time, so a record of other gates, or of
    them in another order, is of a build that did not pass every gate there is now. A record
    whose digest does not match its own file list was altered or damaged.
    """
    problems = []
    about = record.get("release")
    if not (
        isinstance(about, dict)
        and _matches(about.get("name"), versioning.SLUG)
        and _matches(about.get("version"), versioning.VERSION)
    ):
        problems.append("the pass record is damaged: it names no release by name and version")
    if record.get("gates") != list(GATES):
        problems.append(
            f"the release passed the gates {record.get('gates')}, but a release must now pass "
            f"{list(GATES)}, in this order; build it again"
        )
    if record.get("commit") is None:
        problems.append(
            "the pass record names no commit: the release was built outside a git repository, so "
            "there is nothing to tag"
        )
    elif not isinstance(record["commit"], str) or not re.fullmatch(
        r"(?:[a-f0-9]{40}|[a-f0-9]{64})", record["commit"]
    ):
        problems.append("the pass record must name the build commit by its full object ID")
    files = record.get("files")
    if not isinstance(files, dict) or not all(
        isinstance(path, str) and isinstance(digest, str) for path, digest in files.items()
    ):
        problems.append("the pass record is damaged: it lists no file with its digest")
    elif record.get("digest") != digest_of(files):
        problems.append("the pass record is damaged: its digest does not match its file list")
    return problems


def changed(recorded: dict[str, str], found: dict[str, str]) -> list[str]:
    """Every file that was added, removed or changed since the build passed.

    ``recorded`` is the file list of the pass record and ``found`` what the release holds now.
    """
    problems = []
    for path in sorted(recorded.keys() - found.keys()):
        problems.append(f"{path}: removed since the build passed")
    for path in sorted(found.keys() - recorded.keys()):
        problems.append(f"{path}: added since the build passed")
    for path in sorted(recorded.keys() & found.keys()):
        if recorded[path] != found[path]:
            problems.append(f"{path}: changed since the build passed")
    return problems


def _matches(value: Any, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def sha256(path: Path) -> str:
    """Return the SHA-256 of a file, reading it in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()
