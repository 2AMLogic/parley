"""The publish step: upload a release that passed every gate and has not changed since, then tag
the repository with its version.

Nothing here runs on its own. ``check`` reads a release and says whether it may go out, and what
going out would do. ``publish`` reserves the version on the Git remote, uploads a verified private
snapshot and completes the release tag. By default the command only shows the plan.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from release import record
from release.build import Problem
from release.gates import WITHDRAWALS, withdrawals_problems
from release.versioning import tag_for
from screening.records import read_manifest

DATASET = "dataset"
ORG = "2AMLogic"
TOKEN = "HF_TOKEN"
RELEASE = "release"
RECORD = "record"
FILES = "files"
TAG = "tag"
HOST = "host"


@dataclass(frozen=True)
class Plan:
    """What a publish would do: which release, to where, and under which tag."""

    release: Path
    excluded: Path
    url: str
    kind: str
    name: str
    version: str
    repo_id: str
    tag: str
    commit: str
    files: dict[str, str]
    sizes: dict[str, int]
    digest: str

    @property
    def tag_ref(self) -> str:
        return f"refs/tags/{self.tag}"

    @property
    def reservation_ref(self) -> str:
        return f"refs/tags/parley-pending/{self.tag}"


class Host(Protocol):
    """A public host a release is uploaded to."""

    token: str | None

    def url(self, repo_id: str, kind: str) -> str: ...

    def upload(self, repo_id: str, kind: str, folder: Path, message: str) -> None: ...


class HuggingFace:
    """The Hugging Face Hub. The package that talks to it is imported only by an upload."""

    site = "https://huggingface.co"

    def __init__(self, token: str | None = None):
        self.token = token

    def url(self, repo_id: str, kind: str) -> str:
        return f"{self.site}/{'datasets/' if kind == DATASET else ''}{repo_id}"

    def upload(self, repo_id: str, kind: str, folder: Path, message: str) -> None:
        """Open the public repository if it is not there, and make its files those in ``folder``.

        A file there that ``folder`` does not hold is removed, or a recording dropped from a later
        release would stay public. The Hub keeps its own ``.gitattributes``, and its older
        revisions still hold what was removed.
        """
        from huggingface_hub import HfApi

        api = HfApi(endpoint=self.site, token=self.token)
        api.create_repo(repo_id, repo_type=kind, private=False, exist_ok=True)
        api.upload_folder(
            repo_id=repo_id,
            folder_path=folder,
            repo_type=kind,
            commit_message=message,
            delete_patterns="*",
        )


def check(
    release: Path, *, excluded: Path, root: Path, org: str = ORG, host: Host | None = None
) -> tuple[list[Problem], Plan | None]:
    """Whether the release at ``release`` may be published, and what publishing it would do.

    It may when the build kept it, when every file in it is as the build left it, and when nobody
    on the withdrawal list ``excluded`` is in it. That list is read here as it is now, because a
    release that has not changed can still hold a speaker who withdrew since it was built. The
    repository at ``root`` is asked only what it holds: whether the commit to tag is in it, and
    whether an existing local tag matches an interrupted publish. No network is touched.
    """
    release = Path(release)
    if not release.is_dir():
        return [Problem(RELEASE, f"{release}: not a directory")], None
    written, problem = record.read(record.record_path(release))
    if problem:
        return [Problem(RECORD, problem)], None
    problems = [Problem(RECORD, one) for one in record.record_problems(written)]
    if problems:
        return problems, None
    about = written["release"]
    files = written["files"]
    name, version = about["name"], about["version"]
    problems = _file_problems(release, files, excluded, name, version)
    if problems:
        return problems, None
    repo_id = f"{org}/{name}"
    host = host if host is not None else HuggingFace(None)
    try:
        sizes = {path: (release / path).stat().st_size for path in files}
    except OSError as error:
        return [Problem(FILES, f"{release}: cannot read file sizes: {error}")], None
    plan = Plan(
        release=release,
        excluded=excluded,
        url=host.url(repo_id, DATASET),
        kind=DATASET,
        name=name,
        version=version,
        repo_id=repo_id,
        tag=tag_for(DATASET, version),
        commit=written["commit"],
        files=files,
        sizes=sizes,
        digest=written["digest"],
    )
    problems = _git_problems(Path(root), plan)
    if problems:
        return problems, None
    return [], plan


def _file_problems(
    folder: Path, recorded: dict[str, str], excluded: Path, name: str, version: str
) -> list[Problem]:
    found, unreadable = record.digests(folder)
    problems = [Problem(FILES, one) for one in [*unreadable, *record.changed(recorded, found)]]
    if problems:
        return problems
    manifest, error = read_manifest(folder)
    if error:
        return [Problem(RECORD, error)]
    if (manifest.get("name"), manifest.get("version")) != (name, version):
        return [Problem(RECORD, "the pass record's name or version differs from manifest.json")]
    return [Problem(WITHDRAWALS, one) for one in withdrawals_problems(folder, excluded)]


def publish(plan: Plan, *, root: Path, host: Host, remote: str = "origin") -> list[Problem]:
    """Verify a private copy against the plan, then publish that copy under a reserved version."""
    root = Path(root)
    problems = _host_problems(host) + _git_problems(root, plan)
    if host.url(plan.repo_id, plan.kind) != plan.url:
        problems.append(Problem(HOST, "the host differs from the verified publish destination"))
    if problems:
        return problems
    if record.digest_of(plan.files) != plan.digest:
        return [Problem(RECORD, "the planned file list differs from the build digest")]
    try:
        with tempfile.TemporaryDirectory(prefix="parley-publish-") as holding:
            snapshot = Path(holding) / "release"
            shutil.copytree(plan.release, snapshot, symlinks=True)
            problems = _file_problems(snapshot, plan.files, plan.excluded, plan.name, plan.version)
            if problems:
                return problems
            return _send(plan, snapshot, root, host, remote)
    except OSError as error:
        return [Problem(FILES, f"cannot stage the release for upload: {error}")]


def _message(plan: Plan) -> str:
    """The identity shared by the host commit, remote reservation and release tag."""
    return "\n".join(
        [
            f"Parley dataset {plan.name}, version {plan.version}",
            f"Built from commit {plan.commit}, and uploaded to {plan.url}",
            f"Release digest: sha256 {plan.digest}",
        ]
    )


def _host_problems(host: Host) -> list[Problem]:
    if not host.token:
        return [Problem(HOST, f"no write token: set {TOKEN} to one the organization accepts")]
    return []


def _git_problems(root: Path, plan: Plan) -> list[Problem]:
    """What stops the tag being made in ``root``, read from the repository alone."""
    if shutil.which("git") is None:
        return [Problem(TAG, "git is not installed, so the release cannot be tagged")]
    if _git(root, "rev-parse", "--git-dir", check=False) is None:
        return [Problem(TAG, f"{root}: not a git repository, so the release cannot be tagged")]
    problems = []
    if _git(root, "cat-file", "-t", plan.commit, check=False) != "commit\n":
        problems.append(Problem(TAG, f"{plan.commit}: not a commit in {root}"))
    ref = plan.tag_ref
    if _git(root, "check-ref-format", ref, check=False) is None:
        problems.append(Problem(TAG, f"{plan.tag}: invalid Git tag name"))
    elif (local := _oid(root, ref)) and not _matches(root, local, plan):
        problems.append(
            Problem(TAG, f"{plan.tag}: already a tag in {root}; a release is tagged once")
        )
    return problems


def _oid(root: Path, ref: str) -> str:
    return (_git(root, "rev-parse", "--verify", "--quiet", ref, check=False) or "").strip()


def _matches(root: Path, oid: str, plan: Plan) -> bool:
    # cat-file with an explicit type also rejects lightweight tags.
    tag = _git(root, "cat-file", "tag", oid, check=False)
    if tag is None:
        return False
    header, _, message = tag.partition("\n\n")
    return (
        header.splitlines()[:3] == [f"object {plan.commit}", "type commit", f"tag {plan.tag}"]
        and message == _message(plan) + "\n"
    )


def _tag_object(root: Path, plan: Plan) -> str:
    """Write the annotated tag object without creating the visible release ref."""
    tagger = _git(root, "var", "GIT_COMMITTER_IDENT").strip()
    content = (
        f"object {plan.commit}\ntype commit\ntag {plan.tag}\ntagger {tagger}\n\n{_message(plan)}\n"
    )
    return _git(root, "mktag", stdin=content).strip()


def _push_destination(root: Path, remote: str) -> str:
    # A named remote can fetch from a different server or push to several servers. All
    # reservation reads and writes must address the same single repository.
    try:
        urls = _git(root, "remote", "get-url", "--push", "--all", "--", remote).splitlines()
    except subprocess.CalledProcessError as error:
        if error.returncode == 2:  # Git also accepts a path or URL in place of a remote name.
            return remote
        raise
    if len(urls) != 1:
        raise ValueError(f"{remote}: publishing requires exactly one push destination")
    return urls[0]


def _reserve(root: Path, plan: Plan, remote: str, dest: str) -> str:
    """Claim the version on the push destination, or resume the exact release already pending."""
    final, pending = plan.tag_ref, plan.reservation_ref
    listing = _git(root, "ls-remote", "--refs", "--", dest, final, pending)
    refs = {ref: oid for oid, ref in (line.split() for line in listing.splitlines())}
    taken = f"{plan.tag}: already a tag on {remote}; a release is tagged once"
    if final in refs:
        raise ValueError(taken)
    if pending in refs:
        oid = refs[pending]
        _git(root, "fetch", "--no-tags", "--no-write-fetch-head", "--", dest, pending)
        if not _matches(root, oid, plan):
            raise ValueError(f"{plan.tag}: reserved on {remote} for a different release")
        return oid

    local = _oid(root, final)
    if local and not _matches(root, local, plan):
        raise ValueError(f"{plan.tag}: the local tag differs from this release")
    oid = local or _tag_object(root, plan)
    # Non-forced tag creation rejects a competing reservation. Require support for the
    # atomic push that will promote this object to the final release tag.
    _git(root, "push", "--atomic", "--no-follow-tags", "--", dest, f"{oid}:{pending}")
    # A previous publisher might have completed and freed the reservation after our listing.
    if _git(root, "ls-remote", "--refs", "--", dest, final).strip():
        _git(
            root,
            "push",
            "--no-follow-tags",
            f"--force-with-lease={pending}:{oid}",
            "--",
            dest,
            f":{pending}",
        )
        raise ValueError(taken)
    return oid


def _send(plan: Plan, snapshot: Path, root: Path, host: Host, remote: str) -> list[Problem]:
    final, pending = plan.tag_ref, plan.reservation_ref
    try:
        dest = _push_destination(root, remote)
        oid = _reserve(root, plan, remote, dest)
    except ValueError as error:
        return [Problem(TAG, str(error))]
    except subprocess.CalledProcessError as error:
        return [Problem(TAG, f"{plan.tag}: cannot reserve the version on {remote} ({_why(error)})")]
    try:
        host.upload(plan.repo_id, plan.kind, snapshot, _message(plan))
    except Exception as error:
        return [Problem(HOST, f"{plan.url}: the upload failed: {error}")]
    try:
        # A retry accepts only a local tag for this very release. Also fence concurrent local edits.
        local = _oid(root, final)
        if local and not _matches(root, local, plan):
            return [Problem(TAG, f"{plan.tag}: the local tag differs from the uploaded release")]
        _git(root, "update-ref", final, oid, local)
        _git(
            root,
            "push",
            "--atomic",
            "--no-follow-tags",
            f"--force-with-lease={pending}:{oid}",
            f"--force-with-lease={final}:",
            "--",
            dest,
            f"{oid}:{final}",
            f":{pending}",
        )
    except subprocess.CalledProcessError as error:
        return [
            Problem(
                TAG,
                f"{plan.tag}: uploaded to {plan.url}, but completing the tag on "
                f"{remote} failed ({_why(error)}); retry with the same release",
            )
        ]
    return []


def _git(root: Path, *args: str, check: bool = True, stdin: str | None = None) -> str | None:
    """What ``git`` printed for ``args`` in ``root``; ``None`` when it failed and ``check`` is
    off."""
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=check,
        capture_output=True,
        input=stdin,
        encoding="utf-8",
        errors="surrogateescape",
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    return result.stdout if result.returncode == 0 else None


def _why(error: subprocess.CalledProcessError) -> str:
    """The line of what a failed ``git`` said that names the failure, so a problem stays short."""
    said = (error.stderr or error.stdout or "").strip().splitlines()
    for start in ("fatal:", "! ", "error:"):
        found = next((line.strip() for line in said if line.strip().startswith(start)), None)
        if found:
            return found
    return said[-1] if said else f"exit status {error.returncode}"
