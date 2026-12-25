"""The publish step: only a release that passed every gate and did not change since goes out."""

import inspect
import json
import os
import socket
import sys
import types
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from release import publish, record
from release.__main__ import main
from release.gates import GATES
from tests.release.support import (
    arguments,
    built,
    files,
    git,
    leftovers,
    register_root,
    remote,
    repository,
)
from tests.release.test_build import BREAK, RELEASE, summary
from tests.screening.support import write_json

NAME, VERSION = "parley-validation-fixture", "0.0.0"
TAG = f"dataset-v{VERSION}"
REPO_ID = f"2AMLogic/{NAME}"
URL = f"https://huggingface.co/datasets/{REPO_ID}"


def run(*argv):
    return main([str(arg) for arg in argv])


def lines(capsys):
    return capsys.readouterr().out.splitlines()


def alter(release):
    (release / "README.md").write_text("edited by hand\n", encoding="utf-8")


def add(release):
    (release / "extra.txt").write_text("added\n", encoding="utf-8")


def remove(release):
    (release / "ATTRIBUTION.md").unlink()


def link(release):
    os.symlink("LICENSE", release / "shortcut")


CHANGE = {"changed": alter, "added": add, "removed": remove}


class FakeHost:
    """A host that records what it is asked to upload, and uploads nothing."""

    def __init__(self, token=None):
        self.token = token
        self.uploads = []

    def url(self, repo_id, kind):
        return f"https://huggingface.co/{'datasets/' if kind == 'dataset' else ''}{repo_id}"

    def upload(self, repo_id, kind, folder, message):
        self.uploads.append((repo_id, kind, Path(folder), message))


@pytest.fixture(autouse=True)
def identity(monkeypatch):
    """A git identity for every test, as a runner with no global git config has none to tag with."""
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "Parley tests")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "tests@example.invalid")


@pytest.fixture
def host(monkeypatch):
    fake = FakeHost(token="a-test-token")
    monkeypatch.setattr(publish, "HuggingFace", lambda token: fake)
    return fake


def publish_args(release, excluded, repo, *more):
    return ["publish", release, "--excluded", excluded, "--root", repo, *more]


def record_of(release):
    return release.with_name(release.name + record.PASSED)


def rewrite(release, **changes):
    path = record_of(release)
    write_json(path, json.loads(path.read_text(encoding="utf-8")) | changes)
    return path


def tags(root):
    return git("tag", "--list", root=root).split()


def remote_tags(origin):
    listing = git("ls-remote", "--tags", str(origin))
    return sorted(line.split("refs/tags/")[-1] for line in listing.splitlines())


def said(problem):
    return problem.step, problem.message


class TestPassRecord:
    def test_a_passing_build_writes_a_pass_record_beside_the_release(self, tmp_path):
        repo, release, _ = built(tmp_path)

        path = record_of(release)
        assert path.is_file()
        assert files(release) == RELEASE
        assert leftovers(tmp_path / "data") == []
        digests, problems = record.digests(release)
        assert problems == []
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "format": record.FORMAT,
            "version": record.VERSION,
            "release": {
                "name": NAME,
                "version": VERSION,
                "date": "2026-12-22",
                "licence": "CC-BY-4.0",
            },
            "commit": git("rev-parse", "HEAD", root=repo),
            "gates": list(GATES),
            "digest": record.digest_of(digests),
            "files": digests,
        }
        assert all(len(sha) == 64 for sha in digests.values())

    def test_a_build_built_outside_a_repository_records_no_commit(self, tmp_path):
        args, _ = arguments(tmp_path, register=register_root(tmp_path / "repository"))

        assert run(*args) == 0

        written = json.loads(record_of(tmp_path / "release").read_text(encoding="utf-8"))
        assert written["commit"] is None

    def test_a_build_that_cannot_write_the_record_leaves_no_release(
        self, tmp_path, capsys, monkeypatch
    ):
        args, _ = arguments(tmp_path)
        out = tmp_path / "release"

        def refuse(*args):
            raise OSError("disk full")

        monkeypatch.setattr(record, "write", refuse)

        assert run(*args) == 1

        assert not out.exists() and not record_of(out).exists()
        assert leftovers(tmp_path) == []
        assert capsys.readouterr().err.splitlines() == [
            f"build: the pass record could not be written beside {out}: disk full",
            summary(1, out),
        ]

    def test_when_the_release_cannot_be_moved_into_place_no_record_is_left(
        self, tmp_path, monkeypatch
    ):
        args, _ = arguments(tmp_path)
        out = tmp_path / "release"

        def refuse(*args):
            raise OSError("no room")

        monkeypatch.setattr("release.build.os.rename", refuse)

        assert run(*args) == 1

        assert not out.exists() and not record_of(out).exists()
        assert leftovers(tmp_path) == []

    @pytest.mark.parametrize("gate", GATES)
    def test_a_build_a_gate_refused_leaves_no_record(self, tmp_path, gate):
        args, excluded = arguments(tmp_path)
        BREAK[gate](args, excluded)

        assert run(*args) == 1

        assert not (tmp_path / "release").exists()
        assert not record_of(tmp_path / "release").exists()
        assert leftovers(tmp_path) == []


class TestRefused:
    @pytest.mark.parametrize(
        ("how", "path"),
        [("changed", "README.md"), ("added", "extra.txt"), ("removed", "ATTRIBUTION.md")],
    )
    def test_a_release_that_changed_since_it_passed_is_refused(self, tmp_path, how, path):
        repo, release, excluded = built(tmp_path)
        CHANGE[how](release)

        problems, plan = publish.check(release, excluded=excluded, root=repo)

        assert plan is None
        assert [said(problem) for problem in problems] == [
            ("files", f"{path}: {how} since the build passed")
        ]

    def test_a_symlink_in_the_release_is_refused(self, tmp_path):
        repo, release, excluded = built(tmp_path)
        link(release)

        problems, _ = publish.check(release, excluded=excluded, root=repo)

        assert [problem.step for problem in problems] == ["files"]
        assert problems[0].message.startswith("shortcut:")

    def test_a_release_without_its_record_is_refused(self, tmp_path):
        repo, release, excluded = built(tmp_path)
        record_of(release).unlink()

        problems, plan = publish.check(release, excluded=excluded, root=repo)

        assert plan is None
        assert [said(problem) for problem in problems] == [
            (
                "record",
                f"{record_of(release)}: no pass record; publish only a release that "
                "`python -m release build` kept",
            )
        ]

    def test_a_release_that_is_not_there_is_refused(self, tmp_path):
        problems, plan = publish.check(tmp_path / "nowhere", excluded=Path("x"), root=tmp_path)

        assert plan is None
        assert [said(problem) for problem in problems] == [
            ("release", f"{tmp_path / 'nowhere'}: not a directory")
        ]

    @pytest.mark.parametrize(
        "gates",
        [GATES[:-1], GATES + ("licence",), ("audio", *GATES[:-1])],
    )
    def test_a_record_that_passed_other_gates_is_refused(self, tmp_path, gates):
        repo, release, excluded = built(tmp_path)
        rewrite(release, gates=list(gates))

        problems, _ = publish.check(release, excluded=excluded, root=repo)

        assert [said(problem) for problem in problems] == [
            (
                "record",
                f"the release passed the gates {list(gates)}, but a release must now pass "
                f"{list(GATES)}, in this order; build it again",
            )
        ]

    def test_a_record_that_names_no_release_is_refused(self, tmp_path):
        repo, release, excluded = built(tmp_path)
        path = record_of(release)
        written = json.loads(path.read_text(encoding="utf-8"))
        write_json(path, {key: value for key, value in written.items() if key != "release"})

        problems, _ = publish.check(release, excluded=excluded, root=repo)

        assert [said(problem) for problem in problems] == [
            ("record", "the pass record is damaged: it names no release by name and version")
        ]

    def test_a_record_naming_no_commit_is_refused(self, tmp_path):
        repo, release, excluded = built(tmp_path)
        rewrite(release, commit=None)

        problems, _ = publish.check(release, excluded=excluded, root=repo)

        assert [said(problem) for problem in problems] == [
            (
                "record",
                "the pass record names no commit: the release was built outside a git "
                "repository, so there is nothing to tag",
            )
        ]

    def test_a_record_whose_digest_does_not_match_its_files_is_refused(self, tmp_path):
        repo, release, excluded = built(tmp_path)
        rewrite(release, digest="0" * 64)

        problems, _ = publish.check(release, excluded=excluded, root=repo)

        assert [said(problem) for problem in problems] == [
            ("record", "the pass record is damaged: its digest does not match its file list")
        ]

    @pytest.mark.parametrize("text", ["{not json", "[]", '{"format": "something-else"}'])
    def test_a_record_that_is_no_pass_record_is_refused(self, tmp_path, text):
        repo, release, excluded = built(tmp_path)
        record_of(release).write_text(text, encoding="utf-8")

        problems, _ = publish.check(release, excluded=excluded, root=repo)

        assert [problem.step for problem in problems] == ["record"]

    def test_a_speaker_who_withdrew_since_the_build_stops_the_publish(self, tmp_path):
        repo, release, excluded = built(tmp_path)
        excluded.write_text("S0001\n", encoding="utf-8")

        problems, plan = publish.check(release, excluded=excluded, root=repo)

        assert plan is None
        assert [said(problem) for problem in problems] == [
            ("withdrawals", "S0001: manifest.json"),
            ("withdrawals", "S0001: sessions/SE0001.json"),
            ("withdrawals", "S0001: speakers/S0001.json"),
        ]

    def test_a_missing_withdrawal_list_stops_the_publish(self, tmp_path):
        repo, release, _ = built(tmp_path)
        fresh = tmp_path / "fresh.txt"

        problems, _ = publish.check(release, excluded=fresh, root=repo)

        assert [said(problem) for problem in problems] == [("withdrawals", f"{fresh}: not found")]

    def test_a_malformed_withdrawal_list_stops_the_publish(self, tmp_path):
        repo, release, _ = built(tmp_path)
        fresh = tmp_path / "fresh.txt"
        fresh.write_text("S000O\n", encoding="utf-8")

        problems, _ = publish.check(release, excluded=fresh, root=repo)

        assert [said(problem) for problem in problems] == [
            ("withdrawals", f"{fresh}:1: 'S000O' is not a speaker code")
        ]


class TestTag:
    def test_a_tag_already_in_the_repository_is_never_reused(self, tmp_path):
        repo, release, excluded = built(tmp_path)
        git("tag", TAG, root=repo)

        problems, plan = publish.check(release, excluded=excluded, root=repo)

        assert plan is None
        assert [said(problem) for problem in problems] == [
            ("tag", f"{TAG}: already a tag in {repo}; a release is tagged once")
        ]

    def test_a_tag_already_on_the_remote_stops_the_publish_before_any_upload(self, tmp_path, host):
        repo, release, excluded = built(tmp_path)
        remote(repo)
        git("tag", TAG, root=repo)
        git("push", "-q", "origin", f"refs/tags/{TAG}", root=repo)
        git("tag", "-d", TAG, root=repo)
        problems, plan = publish.check(release, excluded=excluded, root=repo)
        assert problems == []

        found = publish.publish(plan, root=repo, host=host, remote="origin")

        assert host.uploads == []
        assert [said(problem) for problem in found] == [
            ("tag", f"{TAG}: already a tag on origin; a release is tagged once")
        ]

    def test_a_commit_the_repository_does_not_have_is_refused(self, tmp_path):
        repo, release, excluded = built(tmp_path)
        elsewhere = repository(tmp_path / "elsewhere", "another repository")
        problems, plan = publish.check(release, excluded=excluded, root=repo)
        assert problems == []

        found = publish.publish(plan, root=elsewhere, host=FakeHost("t"), remote="origin")

        assert [said(problem) for problem in found] == [
            ("tag", f"{plan.commit}: not a commit in {elsewhere}")
        ]

    def test_a_directory_that_is_no_repository_is_refused(self, tmp_path):
        repo, release, excluded = built(tmp_path)
        plain = tmp_path / "plain"
        plain.mkdir()
        problems, plan = publish.check(release, excluded=excluded, root=repo)
        assert problems == []

        found = publish.publish(plan, root=plain, host=FakeHost("t"), remote="origin")

        assert [said(problem) for problem in found] == [
            ("tag", f"{plain}: not a git repository, so the release cannot be tagged")
        ]

    def test_without_git_nothing_is_tagged(self, tmp_path, capsys, host, monkeypatch):
        repo, release, excluded = built(tmp_path)
        monkeypatch.setattr(publish.shutil, "which", lambda name: None)

        assert run(*publish_args(release, excluded, repo)) == 1

        assert capsys.readouterr().err.splitlines() == [
            "tag: git is not installed, so the release cannot be tagged",
            "1 problem found; nothing is uploaded or tagged",
        ]
        assert host.uploads == [] and tags(repo) == []


class TestDryRun:
    def test_the_dry_run_shows_what_would_be_uploaded_and_tagged(self, tmp_path, capsys, host):
        repo, release, excluded = built(tmp_path)
        digests, _ = record.digests(release)
        shown = [
            f"  {path}  {(release / path).stat().st_size:,} bytes  sha256 {sha}"
            for path, sha in sorted(digests.items())
        ]
        total = sum((release / path).stat().st_size for path in digests)
        commit = git("rev-parse", "HEAD", root=repo)

        assert run(*publish_args(release, excluded, repo)) == 0

        assert lines(capsys) == [
            f"would upload {len(digests)} files ({total:,} bytes) from {release} to {URL}",
            *shown,
            f"would tag commit {commit} as {TAG} and push it to origin",
            "DRY RUN: nothing is uploaded or tagged; run again with --yes to publish",
        ]
        assert capsys.readouterr().err == ""
        assert host.uploads == []
        assert tags(repo) == []

    def test_the_dry_run_opens_no_network_socket(self, tmp_path, monkeypatch, host):
        def refuse(*args, **kwargs):
            raise AssertionError("the dry run went to the network")

        repo, release, excluded = built(tmp_path)
        git("remote", "add", "origin", "/nonexistent/remote.git", root=repo)
        monkeypatch.setattr(socket, "socket", refuse)
        monkeypatch.setattr(socket, "getaddrinfo", refuse)

        assert run(*publish_args(release, excluded, repo)) == 0

        assert host.uploads == []
        assert tags(repo) == []

    def test_the_dry_run_names_the_organization_asked_for(self, tmp_path, capsys, host):
        repo, release, excluded = built(tmp_path)

        assert run(*publish_args(release, excluded, repo, "--org", "other-org")) == 0

        assert lines(capsys)[0].endswith(f" to https://huggingface.co/datasets/other-org/{NAME}")

    def test_a_refused_release_shows_no_plan(self, tmp_path, capsys, host):
        repo, release, excluded = built(tmp_path)
        add(release)

        assert run(*publish_args(release, excluded, tmp_path)) == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.splitlines() == [
            "files: extra.txt: added since the build passed",
            "1 problem found; nothing is uploaded or tagged",
        ]
        assert host.uploads == []


class TestPublish:
    def test_publishing_uploads_first_and_then_tags(self, tmp_path, capsys, host):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        commit = git("rev-parse", "HEAD", root=repo)
        digest = record.digest_of(record.digests(release)[0])

        assert run(*publish_args(release, excluded, repo, "--yes")) == 0

        assert [(r, k, f) for r, k, f, _ in host.uploads] == [(REPO_ID, "dataset", release)]
        assert lines(capsys)[-1] == f"OK: published at {URL}; tagged {TAG}"
        assert tags(repo) == [TAG]
        assert git("rev-list", "-n", "1", TAG, root=repo) == commit
        assert git("tag", "-l", "--format=%(taggername) %(taggeremail)", TAG, root=repo) == (
            "Parley tests <tests@example.invalid>"
        )
        assert remote_tags(origin) == sorted([TAG, f"{TAG}^{{}}"])
        message = host.uploads[0][3]
        assert message in git("tag", "-l", "--format=%(contents)", TAG, root=repo)
        assert message == "\n".join(
            [
                f"Parley dataset {NAME}, version {VERSION}",
                f"Built from commit {commit}, and uploaded to {URL}",
                f"Release digest: sha256 {digest}",
            ]
        )

    def test_the_tag_is_made_only_once_the_host_has_the_files(self, tmp_path, host):
        repo, release, excluded = built(tmp_path)
        remote(repo)
        seen = []
        upload = host.upload

        def watching(repo_id, kind, folder, message):
            seen.append(tags(repo))
            upload(repo_id, kind, folder, message)

        host.upload = watching
        problems, plan = publish.check(release, excluded=excluded, root=repo)

        assert publish.publish(plan, root=repo, host=host, remote="origin") == []

        assert seen == [[]]
        assert tags(repo) == [TAG]

    def test_a_failed_upload_leaves_no_tag(self, tmp_path, capsys, host):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)

        def fail(*args):
            raise RuntimeError("the host said no")

        host.upload = fail

        assert run(*publish_args(release, excluded, repo, "--yes")) == 1

        captured = capsys.readouterr()
        assert captured.err.splitlines() == [
            f"host: {URL}: the upload failed: the host said no",
            "1 problem found",
        ]
        assert tags(repo) == [] and remote_tags(origin) == []

    def test_a_tag_that_cannot_be_pushed_is_reported_and_removed(self, tmp_path, capsys, host):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        hook = origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)

        assert run(*publish_args(release, excluded, repo, "--yes")) == 1

        captured = capsys.readouterr()
        assert len(host.uploads) == 1
        said = captured.err.splitlines()
        assert len(said) == 2 and said[1] == "1 problem found"
        assert said[0].startswith(f"tag: {TAG}: uploaded to {URL}, but pushing the tag to origin")
        assert "pre-receive hook declined" in said[0]
        assert said[0].endswith("run the command again with --yes to tag it")
        assert tags(repo) == []

    def test_without_a_write_token_nothing_is_uploaded(self, tmp_path, capsys, monkeypatch):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        fake = FakeHost(token=None)
        monkeypatch.setattr(publish, "HuggingFace", lambda token: fake)
        monkeypatch.delenv(publish.TOKEN, raising=False)

        assert run(*publish_args(release, excluded, repo, "--yes")) == 1

        captured = capsys.readouterr()
        assert fake.uploads == [] and tags(repo) == [] and remote_tags(origin) == []
        assert captured.err.splitlines() == [
            f"host: no write token: set {publish.TOKEN} to one the organization accepts",
            "1 problem found",
        ]

    def test_the_token_comes_from_the_environment_and_is_never_printed(
        self, tmp_path, capsys, monkeypatch
    ):
        repo, release, excluded = built(tmp_path)
        remote(repo)
        made = []
        monkeypatch.setattr(
            publish, "HuggingFace", lambda token: made.append(FakeHost(token)) or made[-1]
        )
        monkeypatch.setenv(publish.TOKEN, "hf_secret_value_for_the_test")

        assert run(*publish_args(release, excluded, repo, "--yes")) == 0

        captured = capsys.readouterr()
        assert len(made[0].uploads) == 1
        assert made[0].token == "hf_secret_value_for_the_test"
        assert "hf_secret_value_for_the_test" not in captured.out + captured.err


class TestHuggingFace:
    class Api:
        """What ``huggingface_hub.HfApi`` is asked, standing in for the package."""

        def __init__(self):
            self.calls = []
            self.token = None
            self.remote = set()

        def __call__(self, token):
            self.token = token
            return self

        def create_repo(self, repo_id, **options):
            self.calls.append(("create_repo", repo_id, options))

        def upload_folder(self, **options):
            """Keep ``remote`` as the Hub would: it drops a file only if a delete pattern matches
            it, and never ``.gitattributes``."""
            self.calls.append(("upload_folder", options))
            folder = Path(options["folder_path"])
            pattern = options.get("delete_patterns")
            if pattern:
                self.remote = {
                    name
                    for name in self.remote
                    if name == ".gitattributes" or not fnmatchcase(name, pattern)
                }
            self.remote |= {
                path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()
            }

    @pytest.fixture
    def api(self, monkeypatch):
        api = TestHuggingFace.Api()
        module = types.ModuleType("huggingface_hub")
        module.HfApi = api
        monkeypatch.setitem(sys.modules, "huggingface_hub", module)
        return api

    def test_the_host_opens_a_public_repository_and_uploads_the_folder(self, tmp_path, api):
        host = publish.HuggingFace("hf_test")

        assert host.url(REPO_ID, "dataset") == URL
        assert host.url("2AMLogic/parley-mt-en-es", "model") == (
            "https://huggingface.co/2AMLogic/parley-mt-en-es"
        )
        host.upload(REPO_ID, "dataset", tmp_path, "a message")

        assert api.token == "hf_test"
        assert api.calls == [
            ("create_repo", REPO_ID, {"repo_type": "dataset", "private": False, "exist_ok": True}),
            (
                "upload_folder",
                {
                    "repo_id": REPO_ID,
                    "folder_path": tmp_path,
                    "repo_type": "dataset",
                    "commit_message": "a message",
                    "delete_patterns": "*",
                },
            ),
        ]

    def test_a_file_dropped_from_a_later_release_is_removed_from_the_host(self, tmp_path, api):
        first, later = tmp_path / "first", tmp_path / "later"
        dropped = "audio/S0001/session/S0001.flac"
        for folder, names in ((first, ["README.md", dropped]), (later, ["README.md"])):
            for name in names:
                (folder / name).parent.mkdir(parents=True, exist_ok=True)
                (folder / name).write_text("x", encoding="utf-8")
        api.remote = {".gitattributes"}
        host = publish.HuggingFace("hf_test")

        host.upload(REPO_ID, "dataset", first, "a message")
        assert dropped in api.remote
        host.upload(REPO_ID, "dataset", later, "a message")

        assert api.remote == {".gitattributes", "README.md"}

    def test_the_hub_s_delete_pattern_reaches_every_depth(self):
        utils = pytest.importorskip("huggingface_hub.utils")
        names = ["README.md", ".hidden", "audio/S0001/session/S0001.flac"]

        assert list(utils.filter_repo_objects(names, allow_patterns="*")) == names

    def test_the_hub_s_api_takes_what_the_host_passes_it(self, tmp_path, monkeypatch):
        hub = pytest.importorskip("huggingface_hub")
        real = {name: getattr(hub.HfApi, name) for name in ("create_repo", "upload_folder")}
        asked = []
        for name in real:
            monkeypatch.setattr(
                hub.HfApi,
                name,
                lambda *args, _name=name, **options: asked.append((_name, args[1:], options)),
            )

        publish.HuggingFace("hf_test").upload(REPO_ID, "dataset", tmp_path, "a message")

        assert [name for name, _, _ in asked] == ["create_repo", "upload_folder"]
        for name, args, options in asked:
            inspect.signature(real[name]).bind(None, *args, **options)

    def test_the_host_is_built_and_named_without_the_package(self, tmp_path, monkeypatch):
        monkeypatch.setitem(sys.modules, "huggingface_hub", None)

        host = publish.HuggingFace("hf_test")

        assert host.url("an-org/a-name", "dataset").endswith("/datasets/an-org/a-name")


def test_the_usage_names_each_command(capsys):
    with pytest.raises(SystemExit) as stopped:
        run("--help")

    assert stopped.value.code == 0
    assert "{assemble,build,publish,check-card}" in capsys.readouterr().out
