"""The publish step: upload a release that passed every gate and has not changed since, then tag
the repository with its version.

Nothing here runs on its own. ``check`` reads a release and says whether it may go out, and what
going out would do; ``publish`` does it, uploading first and tagging after, so a run that stops in
between is run again without harm. The command shows the plan unless it is asked to carry it out.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from release import record
from release.build import Problem
from release.gates import WITHDRAWALS, withdrawals_problems
from release.versioning import tag_for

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
    kind: str
    name: str
    version: str
    repo_id: str
    tag: str
    commit: str
    files: dict[str, str]
    sizes: dict[str, int]
    digest: str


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

        api = HfApi(token=self.token)
        api.create_repo(repo_id, repo_type=kind, private=False, exist_ok=True)
        api.upload_folder(
            repo_id=repo_id,
            folder_path=folder,
            repo_type=kind,
            commit_message=message,
            delete_patterns="*",
        )


def check(
    release: Path, *, excluded: Path, root: Path, org: str = ORG
) -> tuple[list[Problem], Plan | None]:
    """Whether the release at ``release`` may be published, and what publishing it would do.

    It may when the build kept it, when every file in it is as the build left it, and when nobody
    on the withdrawal list ``excluded`` is in it. That list is read here as it is now, because a
    release that has not changed can still hold a speaker who withdrew since it was built. The
    repository at ``root`` is asked only what it holds: whether the commit to tag is in it, and
    that the tag is free there. No network is touched.
    """
    release = Path(release)
    if not release.is_dir():
        return [Problem(RELEASE, f"{release}: not a directory")], None
    written, problem = record.read(record.record_path(release))
    if problem:
        return [Problem(RECORD, problem)], None
    problems = [Problem(RECORD, one) for one in record.record_problems(written)]
    found, unreadable = record.digests(release)
    problems += [Problem(FILES, one) for one in unreadable]
    if isinstance(written.get("files"), dict):
        problems += [Problem(FILES, one) for one in record.changed(written["files"], found)]
    problems += [Problem(WITHDRAWALS, one) for one in withdrawals_problems(release, excluded)]
    if problems:
        return problems, None
    about = written["release"]
    plan = Plan(
        release=release,
        kind=DATASET,
        name=about["name"],
        version=about["version"],
        repo_id=f"{org}/{about['name']}",
        tag=tag_for(DATASET, about["version"]),
        commit=written["commit"],
        files=found,
        sizes={path: (release / path).stat().st_size for path in found},
        digest=written["digest"],
    )
    problems = _git_problems(Path(root), plan)
    if problems:
        return problems, None
    return [], plan


def publish(plan: Plan, *, root: Path, host: Host, remote: str = "origin") -> list[Problem]:
    """Send ``plan``: upload the release, then make its tag in the repository at ``root`` and push
    the tag to ``remote``. What stopped it comes back.

    The upload goes first. A run that stops after it is run again: the host takes the same files
    once more and the tag is made then, whereas a tag made first would name a release that is not
    on the host. A tag is never reused, here or on the remote.
    """
    root = Path(root)
    url = host.url(plan.repo_id, plan.kind)
    problems = _host_problems(host) + _git_problems(root, plan)
    if not problems:
        problems = _remote_tag_problems(root, plan.tag, remote)
    if problems:
        return problems
    try:
        host.upload(plan.repo_id, plan.kind, plan.release, _message(plan, url))
    except Exception as error:
        return [Problem(HOST, f"{url}: the upload failed: {error}")]
    try:
        _git(root, "tag", "-a", plan.tag, plan.commit, "-m", _message(plan, url))
    except subprocess.CalledProcessError as error:
        return [
            Problem(
                TAG,
                f"{plan.tag}: uploaded to {url}, but the tag could not be made in {root} "
                f"({_why(error)})",
            )
        ]
    try:
        _git(root, "push", "-q", remote, f"refs/tags/{plan.tag}")
    except subprocess.CalledProcessError as error:
        _git(root, "tag", "-d", plan.tag, check=False)
        return [
            Problem(
                TAG,
                f"{plan.tag}: uploaded to {url}, but pushing the tag to {remote} failed "
                f"({_why(error)}); run the command again with --yes to tag it",
            )
        ]
    return []


def _message(plan: Plan, url: str) -> str:
    """What the host and the tag both say about the release, so either can be checked later."""
    return "\n".join(
        [
            f"Parley dataset {plan.name}, version {plan.version}",
            f"Built from commit {plan.commit}, and uploaded to {url}",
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
    if _git(root, "cat-file", "-e", f"{plan.commit}^{{commit}}", check=False) is None:
        problems.append(Problem(TAG, f"{plan.commit}: not a commit in {root}"))
    if plan.tag in _git(root, "tag", "--list", plan.tag).split():
        problems.append(
            Problem(TAG, f"{plan.tag}: already a tag in {root}; a release is tagged once")
        )
    return problems


def _remote_tag_problems(root: Path, tag: str, remote: str) -> list[Problem]:
    try:
        listing = _git(root, "ls-remote", "--tags", remote, f"refs/tags/{tag}")
    except subprocess.CalledProcessError as error:
        return [
            Problem(
                TAG, f"{remote}: its tags cannot be read ({_why(error)}), so {tag} may be taken"
            )
        ]
    if listing.strip():
        return [Problem(TAG, f"{tag}: already a tag on {remote}; a release is tagged once")]
    return []


def _git(root: Path, *args: str, check: bool = True) -> str | None:
    """What ``git`` printed for ``args`` in ``root``; ``None`` when it failed and ``check`` is
    off."""
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=check,
        capture_output=True,
        text=True,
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
