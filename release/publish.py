"""The publish step: upload a release that passed every gate and has not changed since, then tag
the repository with its version.

Nothing here runs on its own. ``check`` reads a release and says whether it may go out, and what
going out would do. ``publish`` reserves the version on the Git remote, uploads a verified private
snapshot and completes the release tag. By default the command only shows the plan.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from base64 import b64decode
from collections.abc import Iterator, Set
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from uuid import uuid4

from release import record, withdrawals
from release.build import Problem
from release.gates import (
    WITHDRAWALS,
    excluded_codes,
    speaker_index,
    withdrawals_problems,
    withdrawn_in,
)
from release.versioning import tag_for
from screening.records import read_manifest

if TYPE_CHECKING:
    from huggingface_hub import CommitOperationAdd, CommitOperationDelete, HfApi
    from huggingface_hub.hf_api import RepoFile

DATASET = "dataset"
ORG = "2AMLogic"
TOKEN = "HF_TOKEN"
RELEASE = "release"
RECORD = "record"
FILES = "files"
TAG = "tag"
HOST = "host"
HUB_COMMIT = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
HUB_ATTRIBUTES = ".gitattributes"
HUB_REPO_PART = re.compile(r"\w(?:[\w.-]{0,94}\w)?", re.ASCII)
BEARER_TOKEN = re.compile(r"[A-Za-z0-9._~+/-]+=*")


class _HubProblem(ValueError):
    """A diagnostic produced locally and safe to report without SDK exception details."""


class _WithdrawalRefusal(Exception):
    def __init__(self, problems: list[str]):
        self.problems = problems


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

    def upload(self, plan: Plan, folder: Path, message: str) -> str: ...

    def verify(self, plan: Plan, revision: str) -> None: ...


class HuggingFace:
    """The Hugging Face Hub. The client is loaded only when publishing."""

    site = "https://huggingface.co"

    def __init__(self, token: str | None = None):
        self.token = token.strip(" \t\r\n") if token is not None else None

    def url(self, repo_id: str, kind: str) -> str:
        return f"{self.site}/{'datasets/' if kind == DATASET else ''}{repo_id}"

    def upload(self, plan: Plan, folder: Path, message: str) -> str:
        """Replace the public dataset in a single commit conditional on its current head."""
        from huggingface_hub import CommitOperationDelete, HfApi
        from huggingface_hub.utils import build_hf_headers, get_session, hf_raise_for_status

        api = HfApi(endpoint=self.site, token=self.token)
        api.create_repo(plan.repo_id, repo_type=plan.kind, private=False, exist_ok=True)
        parent = _public_revision(api, plan, revision="main")
        # Check the history of the same parent that the promotion will compare against.
        # This also handles a successful promotion whose response or Git tag push was lost.
        if uploaded := _uploaded_revision(api, plan, parent, message):
            return uploaded
        previous = _hub_files(api, plan, parent)
        if problems := withdrawals_problems(folder, plan.excluded):
            raise _WithdrawalRefusal(problems)

        title, _, description = message.partition("\n")
        _verify_staged_upload(api, plan, folder, title, description)

        additions = _additions(plan, folder)
        deletions = [
            CommitOperationDelete(path_in_repo=path, is_folder=False)
            for path in sorted(previous.keys() - plan.files.keys() - {HUB_ATTRIBUTES})
        ]
        # Transfer any LFS objects needed by the destination without changing its public tree.
        # Destination rules can differ from staging's, so verify the actual commit payload too.
        api.preupload_lfs_files(
            plan.repo_id, additions, repo_type=plan.kind, revision="main", free_memory=False
        )
        payload = _promotion_payload(plan, additions, deletions, title, description, parent)
        headers = {
            **build_hf_headers(token=self.token),
            "Content-Type": "application/x-ndjson",
        }
        session = get_session()
        # Index the files first, so nothing but the list is read between the last check and the
        # request. The lock makes a withdrawal recorded from here on wait until it has ended.
        speakers = speaker_index(folder)
        with _withdrawal_list(plan.excluded):
            codes, problems = excluded_codes(plan.excluded)
            if problems := problems + withdrawn_in(speakers, codes):
                raise _WithdrawalRefusal(problems)
            # All preparation is complete. One conditional request publishes the exact verified
            # payload. A concurrent change to main makes the request fail before it alters it.
            response = session.post(
                f"{self.site}/api/{plan.kind}s/{plan.repo_id}/commit/main",
                headers=headers,
                content=payload,
                follow_redirects=False,
            )
        hf_raise_for_status(response, endpoint_name="commit")
        return response.json()["commitOid"]

    def verify(self, plan: Plan, revision: str) -> None:
        """Compare the publicly readable, immutable Hub revision with the pass record."""
        from huggingface_hub import HfApi

        api = HfApi(endpoint=self.site, token=False)
        if _public_revision(api, plan, revision) != revision:
            raise _HubProblem(f"the Hub did not resolve the requested revision {revision}")
        _verify_tree(api, plan, revision)


@contextmanager
def _withdrawal_list(path: Path) -> Iterator[None]:
    """``withdrawals.locked``, refusing the publish when the list cannot be locked."""
    lock = withdrawals.locked(path)
    try:
        lock.__enter__()
    except OSError as error:
        raise _WithdrawalRefusal([f"{path}: cannot be locked: {error}"]) from None
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def _additions(plan: Plan, folder: Path) -> list[CommitOperationAdd]:
    from huggingface_hub import CommitOperationAdd

    additions = []
    for path in sorted(plan.files):
        try:
            additions.append(CommitOperationAdd(path_in_repo=path, path_or_fileobj=folder / path))
        except ValueError:
            raise _HubProblem(f"the Hub client rejected the file {path!r}") from None
    return additions


def _verify_staged_upload(
    api: HfApi, plan: Plan, folder: Path, title: str, description: str
) -> None:
    """Upload and verify an immutable candidate in a separate, private repository."""
    org = plan.repo_id.split("/")[0]
    stage = replace(plan, repo_id=f"{org}/parley-staging-{uuid4().hex}")
    api.create_repo(stage.repo_id, repo_type=stage.kind, private=True)
    try:
        info = api.repo_info(stage.repo_id, repo_type=stage.kind, revision="main")
        if info.private is not True or not HUB_COMMIT.fullmatch(info.sha or ""):
            raise _HubProblem("the Hub did not identify a private staging repository")
        commit = api.create_commit(
            stage.repo_id,
            repo_type=stage.kind,
            revision="main",
            parent_commit=info.sha,
            operations=_additions(stage, folder),
            commit_message=title,
            commit_description=description,
        )
        if not HUB_COMMIT.fullmatch(commit.oid or ""):
            raise _HubProblem("the Hub did not identify the staged revision by its full commit ID")
        _verify_tree(api, stage, commit.oid)
    finally:
        api.delete_repo(stage.repo_id, repo_type=stage.kind)


def _promotion_payload(
    plan: Plan,
    additions: list[CommitOperationAdd],
    deletions: list[CommitOperationDelete],
    title: str,
    description: str,
    parent: str,
) -> bytes:
    # The SDK's encoder uses the upload modes and ignore rules returned by preupload.
    # Encode in advance so the final withdrawal check runs after all preparation.
    from huggingface_hub._commit_api import _prepare_commit_payload

    payload = list(
        _prepare_commit_payload([*deletions, *additions], {}, title, description, parent)
    )
    digests = {}
    for item in payload:
        value = item["value"]
        if item["key"] == "file":
            digests[value["path"]] = hashlib.sha256(b64decode(value["content"])).hexdigest()
        elif item["key"] == "lfsFile":
            digests[value["path"]] = value["oid"]
    label = "the promotion"
    _verify_paths(plan.files.keys(), digests.keys(), label)
    for path, expected in plan.files.items():
        if digests[path] != expected:
            raise _HubProblem(f"{label} differs from the pass record: {path}: SHA-256 differs")
    if not deletions and all(
        op._remote_oid is not None and op._remote_oid == op._local_oid for op in additions
    ):
        # As with the SDK's no-op path, don't tag a pre-existing tree without our release identity.
        raise _HubProblem(f"Hub revision {parent} does not record this release's identity")
    return b"".join(json.dumps(item).encode() + b"\n" for item in payload)


def _verify_tree(api: HfApi, plan: Plan, revision: str) -> None:
    if _uploaded_revision(api, plan, revision, _message(plan)) != revision:
        raise _HubProblem(f"Hub revision {revision} does not record this release's identity")
    entries = _hub_files(api, plan, revision)
    if HUB_ATTRIBUTES not in plan.files:
        entries.pop(HUB_ATTRIBUTES, None)
    _verify_paths(plan.files.keys(), entries.keys(), f"Hub revision {revision}")

    # LFS metadata contains the file's SHA-256. Read regular blobs to check their digest.
    with tempfile.TemporaryDirectory(prefix="parley-hub-check-") as cache:
        for path, expected in plan.files.items():
            entry = entries[path]
            if entry.lfs is not None:
                digest = entry.lfs.sha256
            else:
                downloaded = api.hf_hub_download(
                    plan.repo_id, path, repo_type=plan.kind, revision=revision, cache_dir=cache
                )
                digest = record.sha256(Path(downloaded))
            if digest != expected:
                raise _HubProblem(
                    f"Hub revision {revision} differs from the pass record: {path}: SHA-256 differs"
                )


def _verify_paths(expected: Set[str], actual: Set[str], label: str) -> None:
    differences = [f"{path}: missing" for path in sorted(expected - actual)] + [
        f"{path}: unexpected" for path in sorted(actual - expected)
    ]
    if differences:
        raise _HubProblem(f"{label} differs from the pass record: " + "; ".join(differences))


def _public_revision(api: HfApi, plan: Plan, revision: str) -> str:
    info = api.repo_info(plan.repo_id, repo_type=plan.kind, revision=revision)
    if info.private is not False or info.gated or info.disabled:
        raise _HubProblem("the destination must be public and ungated, and uploads must be enabled")
    if not HUB_COMMIT.fullmatch(info.sha or ""):
        raise _HubProblem("the Hub did not identify the dataset revision by its full commit ID")
    return info.sha


def _uploaded_revision(api: HfApi, plan: Plan, head: str, message: str) -> str | None:
    title, _, description = message.partition("\n")
    return next(
        (
            commit.commit_id
            for commit in api.list_repo_commits(plan.repo_id, repo_type=plan.kind, revision=head)
            if (commit.title, commit.message.rstrip("\n")) == (title, description)
        ),
        None,
    )


def _hub_files(api: HfApi, plan: Plan, revision: str) -> dict[str, RepoFile]:
    from huggingface_hub.hf_api import RepoFile

    return {
        entry.path: entry
        for entry in api.list_repo_tree(
            plan.repo_id, repo_type=plan.kind, revision=revision, recursive=True
        )
        if isinstance(entry, RepoFile)
    }


def display_remote(remote: str) -> str:
    """Remove URL user information, query and fragment from Git destinations and diagnostics."""

    def redact(match: re.Match[str]) -> str:
        scheme, _, rest = match[0].partition("://")
        rest = re.split(r"[?#]", rest, maxsplit=1)[0]
        authority, slash, path = rest.partition("/")
        return f"{scheme}://{authority.rsplit('@', 1)[-1]}{slash}{path}"

    return re.sub(r"""[A-Za-z][A-Za-z0-9+.-]*://[^\s'"<>]+""", redact, remote)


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
    release = release.resolve()
    written, problem = record.read(record.record_path(release))
    if problem:
        return [Problem(RECORD, problem)], None
    problems = [Problem(RECORD, one) for one in record.record_problems(written)]
    if problems:
        return problems, None
    about = written["release"]
    files = written["files"]
    name, version = about["name"], about["version"]
    repo_id = f"{org}/{name}"
    if problem := _destination_problem(repo_id):
        return [problem], None
    problems = _file_problems(release, files, excluded, name, version)
    if problems:
        return problems, None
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
    if problem := _destination_problem(plan.repo_id):
        return [problem]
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
    if not BEARER_TOKEN.fullmatch(host.token):
        return [Problem(HOST, f"{TOKEN} must contain a single valid bearer token")]
    return []


def _destination_problem(repo_id: str) -> Problem | None:
    # Match the Hub's local repo ID rules without loading the SDK on a dry run.
    org, _, name = repo_id.partition("/")
    if (
        not HUB_REPO_PART.fullmatch(org)
        or not HUB_REPO_PART.fullmatch(name)
        or "--" in repo_id
        or ".." in repo_id
        or repo_id.endswith(".git")
    ):
        return Problem(HOST, "invalid Hub destination: expected one valid organization and name")
    return None


def _host_error(error: Exception, token: str | None) -> str:
    if isinstance(error, _HubProblem):
        return str(error).replace(token, "[redacted]") if token else str(error)
    if isinstance(error, ImportError):
        return "install the publish dependency group to use the Hub client"
    # SDK and transport details can include headers, request URLs or reflected credentials.
    status = getattr(getattr(error, "response", None), "status_code", None)
    if status in (409, 412):
        return f"HTTP {status} (the parent revision changed or the request conflicted)"
    if isinstance(status, int) and 100 <= status < 600:
        return f"HTTP {status}"
    return "the Hub client did not complete the request"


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
    else:
        try:
            _local_revision(root, _oid(root, ref), plan)
        except ValueError:
            problems.append(
                Problem(TAG, f"{plan.tag}: already a tag in {root}; a release is tagged once")
            )
    return problems


def _oid(root: Path, ref: str) -> str:
    return (_git(root, "rev-parse", "--verify", "--quiet", ref, check=False) or "").strip()


def _tag_message(root: Path, oid: str, plan: Plan) -> str | None:
    # cat-file with an explicit type also rejects lightweight tags.
    tag = _git(root, "cat-file", "tag", oid, check=False)
    if tag is None:
        return None
    header, _, message = tag.partition("\n\n")
    if header.splitlines()[:3] == [f"object {plan.commit}", "type commit", f"tag {plan.tag}"]:
        return message.removesuffix("\n")
    return None


def _local_revision(root: Path, oid: str, plan: Plan) -> str | None:
    if not oid:
        return None
    message = _tag_message(root, oid, plan)
    if message == _message(plan):
        # An interrupted publish from before tags recorded the Hub revision.
        return None
    identity, _, revision = (message or "").rpartition("\nHub revision: ")
    if identity != _message(plan) or not HUB_COMMIT.fullmatch(revision):
        raise ValueError(f"{plan.tag}: the local tag belongs to a different release")
    return revision


def _tag_object(root: Path, plan: Plan, revision: str | None = None) -> str:
    """Write an annotated tag object without creating a visible tag ref."""
    tagger = _git(root, "var", "GIT_COMMITTER_IDENT").strip()
    message = _message(plan)
    if revision:
        message += f"\nHub revision: {revision}"
    content = f"object {plan.commit}\ntype commit\ntag {plan.tag}\ntagger {tagger}\n\n{message}\n"
    return _git(root, "mktag", stdin=content).strip()


def _push_destination(root: Path, remote: str) -> str:
    # A named remote can fetch from a different server or push to several servers. All
    # reservation reads and writes must address the same single repository.
    try:
        urls = _git(root, "remote", "get-url", "--push", "--all", "--", remote).splitlines()
    except subprocess.CalledProcessError as error:
        if error.returncode != 2:
            raise
        # A literal URL or path uses the longest pushInsteadOf match, if there is one.
        # In its absence Git applies insteadOf, which --get-url resolves without connecting.
        return _literal_push_url(root, remote)
    if len(urls) != 1:
        raise ValueError(f"{remote}: publishing requires exactly one push destination")
    return urls[0]


def _literal_push_url(root: Path, remote: str) -> str:
    try:
        rules = _git(root, "config", "--null", "--get-regexp", r"^url\..*\.pushinsteadof$")
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:  # No matching setting.
            raise
        rules = ""
    # Git groups prefixes by replacement base and uses the first base on equal-length matches.
    prefixes: dict[str, list[str]] = {}
    for entry in rules.split("\0"):
        key, separator, prefix = entry.partition("\n")
        if separator:
            base = key.removeprefix("url.").removesuffix(".pushinsteadof")
            prefixes.setdefault(base, []).append(prefix)
    matches = (
        (base, prefix)
        for base, values in prefixes.items()
        for prefix in values
        if remote.startswith(prefix)
    )
    match = max(matches, key=lambda rule: len(os.fsencode(rule[1])), default=None)
    if match is not None:
        base, prefix = match
        return base + remote[len(prefix) :]
    return _git(root, "ls-remote", "--get-url", "--", remote).removesuffix("\n")


def _remote_git(root: Path, dest: str, *args: str, refs: tuple[str, ...]) -> str:
    # Resolve through a synthetic URL so Git applies exactly one rewrite. Passing the
    # resolved URL back as an argument would let pushInsteadOf or insteadOf rewrite it again.
    alias = f"parley-publish-{uuid4().hex}"
    return _git(root, *args, "--", alias, *refs, transport=(alias, dest))


def _reserve(root: Path, plan: Plan, remote: str, dest: str) -> str:
    """Claim the version on the push destination, or resume the exact release already pending."""
    final, pending = plan.tag_ref, plan.reservation_ref
    listing = _remote_git(root, dest, "ls-remote", "--refs", refs=(final, pending))
    refs = {ref: oid for oid, ref in (line.split() for line in listing.splitlines())}
    taken = f"{plan.tag}: already a tag on {remote}; a release is tagged once"
    if final in refs:
        raise ValueError(taken)
    if pending in refs:
        oid = refs[pending]
        _remote_git(root, dest, "fetch", "--no-tags", "--no-write-fetch-head", refs=(pending,))
        if _tag_message(root, oid, plan) != _message(plan):
            raise ValueError(f"{plan.tag}: reserved on {remote} for a different release")
        return oid

    oid = _tag_object(root, plan)
    # Non-forced tag creation rejects a competing reservation. Require support for the
    # atomic push that will promote this object to the final release tag.
    _remote_git(root, dest, "push", "--atomic", "--no-follow-tags", refs=(f"{oid}:{pending}",))
    # A previous publisher might have completed and freed the reservation after our listing.
    if _remote_git(root, dest, "ls-remote", "--refs", refs=(final,)).strip():
        _remote_git(
            root,
            dest,
            "push",
            "--no-follow-tags",
            f"--force-with-lease={pending}:{oid}",
            refs=(f":{pending}",),
        )
        raise ValueError(taken)
    return oid


def _send(plan: Plan, snapshot: Path, root: Path, host: Host, remote: str) -> list[Problem]:
    final, pending = plan.tag_ref, plan.reservation_ref
    shown = display_remote(remote)
    try:
        local = _oid(root, final)
        saved = _local_revision(root, local, plan)
        dest = _push_destination(root, remote)
        reservation = _reserve(root, plan, shown, dest)
    except ValueError as error:
        return [Problem(TAG, display_remote(str(error)))]
    except subprocess.CalledProcessError as error:
        return [Problem(TAG, f"{plan.tag}: cannot reserve the version on {shown} ({_why(error)})")]

    try:
        revision = saved or host.upload(plan, snapshot, _message(plan))
    except _WithdrawalRefusal as error:
        return [Problem(WITHDRAWALS, message) for message in error.problems]
    except Exception as error:
        return [Problem(HOST, f"{plan.url}: the upload failed: {_host_error(error, host.token)}")]

    try:
        if not HUB_COMMIT.fullmatch(revision or ""):
            raise _HubProblem("the upload did not return a full Hub revision")
        host.verify(plan, revision)
    except Exception as error:
        detail = _host_error(error, host.token)
        return [Problem(HOST, f"{plan.url}: cannot verify the publication: {detail}")]

    # A retry can reach the tag step through a saved or historical revision, without uploading.
    if problems := withdrawals_problems(snapshot, plan.excluded):
        return [Problem(WITHDRAWALS, message) for message in problems]

    try:
        # Reuse the verified revision when retrying a failed Git push, and fence local edits.
        oid = local if saved else _tag_object(root, plan, revision)
        _git(root, "update-ref", final, oid, local)
        _remote_git(
            root,
            dest,
            "push",
            "--atomic",
            "--no-follow-tags",
            f"--force-with-lease={pending}:{reservation}",
            f"--force-with-lease={final}:",
            refs=(f"{oid}:{final}", f":{pending}"),
        )
    except subprocess.CalledProcessError as error:
        return [
            Problem(
                TAG,
                f"{plan.tag}: verified at {plan.url}/tree/{revision}, but completing the tag on "
                f"{shown} failed ({_why(error)}); retry with the same release",
            )
        ]
    return []


def _git(
    root: Path,
    *args: str,
    check: bool = True,
    stdin: str | None = None,
    transport: tuple[str, str] | None = None,
) -> str | None:
    """What ``git`` printed for ``args`` in ``root``; ``None`` when it failed and ``check`` is
    off."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if args[0] not in {"fetch", "ls-remote", "push"} or "--get-url" in args:
        # Deny every transport even on older Git versions without GIT_NO_LAZY_FETCH.
        env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    if transport is not None:
        alias, dest = transport
        # Separate keys and values allow destinations with '=' in their path or query.
        first = int(env.get("GIT_CONFIG_COUNT") or "0")
        for index, setting in enumerate(("insteadOf", "pushInsteadOf"), start=first):
            env[f"GIT_CONFIG_KEY_{index}"] = f"url.{dest}.{setting}"
            env[f"GIT_CONFIG_VALUE_{index}"] = alias
        env["GIT_CONFIG_COUNT"] = str(first + 2)
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=check,
        capture_output=True,
        input=stdin,
        encoding="utf-8",
        errors="surrogateescape",
        env=env,
    )
    return result.stdout if result.returncode == 0 else None


def _why(error: subprocess.CalledProcessError) -> str:
    """The line of what a failed ``git`` said that names the failure, so a problem stays short."""
    said = (error.stderr or error.stdout or "").strip().splitlines()
    for start in ("fatal:", "! ", "error:"):
        found = next((line.strip() for line in said if line.strip().startswith(start)), None)
        if found:
            return display_remote(found)
    return display_remote(said[-1]) if said else f"exit status {error.returncode}"
