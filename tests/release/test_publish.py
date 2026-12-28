"""The publish step: only a release that passed every gate and did not change since goes out."""

import json
import os
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from release import build, publish, record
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
from tests.sources.support import ACCEPTED, REJECTED, write

NAME, VERSION = "parley-validation-fixture", "0.0.0"
TAG = f"dataset-v{VERSION}"
PENDING = f"parley-pending/{TAG}"
REPO_ID = f"2AMLogic/{NAME}"
URL = f"https://huggingface.co/datasets/{REPO_ID}"
HUB_REVISION = "a" * 40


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
        self.verified = []

    def url(self, repo_id, kind):
        return f"https://huggingface.co/{'datasets/' if kind == 'dataset' else ''}{repo_id}"

    def upload(self, plan, folder, message):
        contents = {name: (folder / name).read_bytes() for name in files(folder)}
        self.uploads.append((plan.repo_id, plan.kind, contents, message))
        return HUB_REVISION

    def verify(self, plan, revision):
        self.verified.append((plan.repo_id, revision))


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


def rewrite(release, /, **changes):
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


def competing_build(tmp_path, repo, origin, difference):
    """A second checkout with the same version and one different part of its identity."""
    other = tmp_path / "other-repository"
    git("clone", "-q", str(repo), str(other))
    git("remote", "set-url", "origin", str(origin), root=other)
    if difference == "commit":
        git("commit", "-q", "--allow-empty", "-m", "another commit", root=other)
    args, other_excluded = arguments(tmp_path / "other-data", register=other)
    if difference == "digest":
        args += ["--source", "librispeech"]
    assert run(*args) == 0
    other_release = tmp_path / "other-data" / "release"
    org = "another-org" if difference == "destination" else publish.ORG
    problems, other_plan = publish.check(
        other_release, excluded=other_excluded, root=other, org=org
    )
    assert not problems
    return other, other_plan


class TestPassRecord:
    def test_build_gates_configs_and_manifests_at_the_pinned_commit(self, tmp_path, capsys):
        repo = repository(tmp_path / "repository")
        config = write(repo, "training/mt/train.yml", f"sources: [{REJECTED}]\n")
        manifest = write(repo, "data/manifest.jsonl", json.dumps({"source": REJECTED}))
        git("add", "-A", root=repo)
        git("commit", "-qm", "add inputs with rejected sources", root=repo)
        config.write_text(f"sources: [{ACCEPTED}]\n", encoding="utf-8")
        manifest.unlink()

        args, _ = arguments(tmp_path / "data", register=repo)
        release_manifest = args[1] / "manifest.json"
        write_json(
            release_manifest, json.loads(release_manifest.read_bytes()) | {"sources": [REJECTED]}
        )
        assert run(*args) == 1

        errors = capsys.readouterr().err
        for path in (config, manifest):
            assert any(
                str(path.relative_to(repo)) in line and f"'{REJECTED}' is rejected" in line
                for line in errors.splitlines()
            )
        assert any(
            line.startswith("sources: ")
            and f"manifest.json: $.sources[0]: '{REJECTED}' is rejected" in line
            for line in errors.splitlines()
        )
        out = tmp_path / "data" / "release"
        assert not out.exists() and not record_of(out).exists()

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

    @pytest.mark.parametrize("move_head", [False, True])
    def test_build_uses_inputs_from_the_commit_pinned_before_screening(
        self, tmp_path, monkeypatch, move_head
    ):
        repo = repository(tmp_path / "repository")
        commit = git("rev-parse", "HEAD", root=repo)
        licence = repo / "LICENSES" / "CC-BY-4.0.txt"
        original = licence.read_bytes()
        args, _ = arguments(tmp_path / "data", register=repo)
        apply_release = build.apply_release

        def edit_inputs():
            licence.write_bytes(original + b"\n")
            (repo / "sources.yml").write_text("version: 1\nsources: []\n", encoding="utf-8")

        def move_during_build(*args):
            edit_inputs()
            git("commit", "-qam", "change release inputs", root=repo)
            return apply_release(*args)

        if move_head:
            monkeypatch.setattr(build, "apply_release", move_during_build)
        else:
            edit_inputs()

        assert run(*args, "--source", "librispeech") == 0
        release = tmp_path / "data" / "release"
        assert (release / "LICENSE").read_bytes() == original
        assert "LibriSpeech" in (release / "ATTRIBUTION.md").read_text(encoding="utf-8")
        assert json.loads(record_of(release).read_bytes())["commit"] == commit

    def test_a_preexisting_pass_record_is_preserved(self, tmp_path):
        args, _ = arguments(tmp_path)
        out = tmp_path / "release"
        path = record_of(out)
        path.write_bytes(b"existing record")

        assert run(*args) == 1

        assert path.read_bytes() == b"existing record"
        assert not out.exists()

    def test_competing_builds_keep_the_winners_release_and_record(self, tmp_path, monkeypatch):
        out = tmp_path / "release"
        builds = []
        commits = []
        for index in range(2):
            directory = tmp_path / str(index)
            repo = repository(directory / "repository", f"build {index}")
            args, _ = arguments(directory, register=repo)
            args[args.index("--out") + 1] = out
            builds.append(args)
            commits.append(git("rev-parse", "HEAD", root=repo))

        ready = Barrier(2)
        write = record.write

        def race(passed, path):
            write(passed, path)
            ready.wait(timeout=10)

        monkeypatch.setattr(record, "write", race)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda args: run(*args), builds))

        assert sorted(results) == [0, 1]
        written = json.loads(record_of(out).read_bytes())
        assert written == record.passed(out, commits[results.index(0)])
        assert leftovers(tmp_path) == []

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
    @pytest.mark.parametrize("old_version", [1, 2])
    def test_a_legacy_record_does_not_attest_that_the_build_inputs_were_committed(
        self, tmp_path, capsys, old_version
    ):
        repo, release, excluded = built(tmp_path)
        rewrite(release, version=old_version)

        assert run(*publish_args(release, excluded, repo)) == 1
        assert f"pass record version {old_version}; rebuild" in capsys.readouterr().err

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

    @pytest.mark.parametrize("changes", [{"name": "another-dataset"}, {"version": "2.0.0"}])
    def test_the_sidecar_cannot_redirect_the_verified_manifest(self, tmp_path, host, changes):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        about = json.loads(record_of(release).read_bytes())["release"]
        rewrite(release, release=about | changes)

        problems, plan = publish.check(release, excluded=excluded, root=repo)

        assert plan is None and "manifest.json" in problems[0].message
        assert run(*publish_args(release, excluded, repo, "--yes")) == 1
        assert not host.uploads and not remote_tags(origin)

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

    def test_the_build_commit_cannot_be_a_moving_ref(self, tmp_path):
        repo, release, excluded = built(tmp_path)
        rewrite(release, commit="HEAD")

        problems, plan = publish.check(release, excluded=excluded, root=repo)

        assert plan is None and "full object ID" in problems[0].message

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
    def test_a_schema_version_that_cannot_be_a_git_tag_is_refused(self, tmp_path, host):
        repo = repository(tmp_path / "repository")
        origin = remote(repo)
        args, excluded = arguments(tmp_path, register=repo)
        manifest = args[1] / "manifest.json"
        write_json(manifest, json.loads(manifest.read_bytes()) | {"version": "1.0.0-rc.lock"})
        assert run(*args) == 0

        problems, plan = publish.check(tmp_path / "release", excluded=excluded, root=repo)

        assert plan is None and "invalid Git tag" in problems[0].message
        assert run(*publish_args(tmp_path / "release", excluded, repo, "--yes")) == 1
        assert not host.uploads and not remote_tags(origin)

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
            f"would reserve refs/tags/{PENDING} on origin before uploading",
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

    def test_a_partial_clone_does_not_fetch_the_missing_build_commit(
        self, tmp_path, monkeypatch, capsys, host
    ):
        repo, release, excluded = built(tmp_path)
        commit = git("rev-parse", "HEAD", root=repo)
        origin = remote(repo)
        git("config", "uploadpack.allowFilter", "true", root=origin)
        git("config", "uploadpack.allowAnySHA1InWant", "true", root=origin)
        git("commit", "--allow-empty", "-m", "after the build", root=repo)
        git("push", "origin", "main", root=repo)
        clone = tmp_path / "partial"
        git("clone", "--filter=blob:none", "--depth=1", origin.as_uri(), str(clone))
        trace = tmp_path / "git.trace"
        monkeypatch.setenv("GIT_TRACE", str(trace))

        assert run(*publish_args(release, excluded, clone)) == 1

        assert f"{commit}: not a commit in {clone}" in capsys.readouterr().err
        assert "upload-pack" not in trace.read_text(encoding="utf-8")
        assert not host.uploads

    def test_publish_dot_finds_the_pass_record_beside_the_release(
        self, tmp_path, monkeypatch, capsys, host
    ):
        repo, release, excluded = built(tmp_path)
        monkeypatch.chdir(release)

        assert record.record_path(Path(".")) == record_of(release)
        assert run(*publish_args(".", excluded, repo)) == 0

        assert f"from {release} to {URL}" in capsys.readouterr().out

    @pytest.mark.parametrize("confirmed", [False, True])
    def test_remote_credentials_are_redacted(self, tmp_path, monkeypatch, capsys, host, confirmed):
        repo, release, excluded = built(tmp_path)
        remote_url = "https://test-user:dummy-password@example.invalid/repo.git?token=dummy-key"
        invoke_git = publish._git

        def fail_remote(root, *args, **kwargs):
            if args[0] == "ls-remote" and "--refs" in args:
                assert kwargs["transport"][1] == remote_url
                raise subprocess.CalledProcessError(
                    1, args, stderr=f"fatal: refused '{remote_url}'"
                )
            return invoke_git(root, *args, **kwargs)

        monkeypatch.setattr(publish, "_git", fail_remote)
        args = publish_args(release, excluded, repo, "--remote", remote_url)
        assert run(*args, *(["--yes"] if confirmed else [])) == int(confirmed)

        captured = capsys.readouterr()
        assert "https://example.invalid/repo.git" in captured.out
        assert "test-user" not in captured.out + captured.err
        assert "dummy-password" not in captured.out + captured.err
        assert "dummy-key" not in captured.out + captured.err
        if confirmed:
            assert "fatal: refused 'https://example.invalid/repo.git'" in captured.err
        assert not host.uploads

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
    @pytest.mark.parametrize("bad_org", ["example/extra", "example--org", "x" * 97])
    def test_invalid_host_destination_leaves_no_reservation_and_can_be_corrected(
        self, tmp_path, capsys, host, bad_org
    ):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        args = publish_args(release, excluded, repo)

        for flags in ((), ("--yes",)):
            assert run(*args, "--org", bad_org, *flags) == 1
            assert "invalid Hub destination" in capsys.readouterr().err
        assert remote_tags(origin) == [] and host.uploads == []

        assert run(*args, "--yes") == 0
        assert len(host.uploads) == 1 and remote_tags(origin) == [TAG, TAG + "^{}"]

    def test_publishing_uploads_first_and_then_tags(self, tmp_path, capsys, host):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        commit = git("rev-parse", "HEAD", root=repo)
        digest = record.digest_of(record.digests(release)[0])

        assert run(*publish_args(release, excluded, repo, "--yes")) == 0

        expected = {name: (release / name).read_bytes() for name in files(release)}
        assert [entry[:3] for entry in host.uploads] == [(REPO_ID, "dataset", expected)]
        assert lines(capsys)[-1] == f"OK: published at {URL}; tagged {TAG}"
        assert tags(repo) == [TAG]
        assert git("rev-list", "-n", "1", TAG, root=repo) == commit
        assert git("tag", "-l", "--format=%(taggername) %(taggeremail)", TAG, root=repo) == (
            "Parley tests <tests@example.invalid>"
        )
        assert remote_tags(origin) == sorted([TAG, f"{TAG}^{{}}"])
        message = host.uploads[0][3]
        tag_message = git("tag", "-l", "--format=%(contents)", TAG, root=repo)
        assert tag_message == message + f"\nHub revision: {HUB_REVISION}"
        assert host.verified == [(REPO_ID, HUB_REVISION)]
        assert message == "\n".join(
            [
                f"Parley dataset {NAME}, version {VERSION}",
                f"Built from commit {commit}, and uploaded to {URL}",
                f"Release digest: sha256 {digest}",
            ]
        )

    def test_original_files_changed_during_upload_do_not_reach_the_host(self, tmp_path, host):
        repo, release, excluded = built(tmp_path)
        remote(repo)
        expected = {name: (release / name).read_bytes() for name in files(release)}
        upload = host.upload
        snapshots = []

        def during_upload(plan, folder, message):
            snapshots.append(folder)
            alter(release)
            add(release)
            remove(release)
            return upload(plan, folder, message)

        host.upload = during_upload
        assert run(*publish_args(release, excluded, repo, "--yes")) == 0

        assert host.uploads[0][2] == expected
        assert not snapshots[0].exists()

    @pytest.mark.parametrize("change", ["content", "link", "withdrawal"])
    def test_snapshot_and_withdrawals_are_verified_against_the_plan(self, tmp_path, host, change):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        problems, plan = publish.check(release, excluded=excluded, root=repo)
        assert not problems
        if change == "withdrawal":
            excluded.write_text("S0001\n", encoding="utf-8")
        elif change == "link":
            link(release)
        else:
            alter(release)

        assert publish.publish(plan, root=repo, host=host)

        assert not host.uploads and not remote_tags(origin)

    def test_the_tag_is_made_only_once_the_host_has_the_files(self, tmp_path, host):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        seen = []

        def watching(plan, revision):
            seen.append((tags(repo), remote_tags(origin)))
            assert len(host.uploads) == 1
            assert revision == HUB_REVISION

        host.verify = watching
        problems, plan = publish.check(release, excluded=excluded, root=repo)

        assert publish.publish(plan, root=repo, host=host, remote="origin") == []

        assert seen == [([], [PENDING, PENDING + "^{}"])]
        assert tags(repo) == [TAG]

    def test_a_failed_upload_leaves_only_the_remote_reservation(self, tmp_path, capsys, host):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)

        def fail(*args):
            raise RuntimeError("the host said no")

        host.upload = fail

        assert run(*publish_args(release, excluded, repo, "--yes")) == 1

        captured = capsys.readouterr()
        assert captured.err.splitlines() == [
            f"host: {URL}: the upload failed: the Hub client did not complete the request",
            "1 problem found",
        ]
        assert tags(repo) == [] and remote_tags(origin) == [PENDING, PENDING + "^{}"]

    def test_an_interruption_between_local_tag_and_push_can_resume(self, tmp_path, capsys, host):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        hook = origin / "hooks" / "pre-receive"
        hook.write_text(
            f"#!/bin/sh\nwhile read old new ref; do\n"
            f'  [ "$ref" != "refs/tags/{TAG}" ] || exit 1\ndone\n',
            encoding="utf-8",
        )
        hook.chmod(0o755)

        assert run(*publish_args(release, excluded, repo, "--yes")) == 1

        captured = capsys.readouterr()
        assert len(host.uploads) == 1
        said = captured.err.splitlines()
        assert len(said) == 2 and said[1] == "1 problem found"
        assert "pre-receive hook declined" in said[0]
        assert "retry with the same release" in said[0]
        assert tags(repo) == [TAG] and remote_tags(origin) == [PENDING, PENDING + "^{}"]

        hook.unlink()
        assert run(*publish_args(release, excluded, repo, "--yes")) == 0
        assert len(host.uploads) == 1
        assert host.verified == [(REPO_ID, HUB_REVISION)] * 2
        assert remote_tags(origin) == [TAG, TAG + "^{}"]

    @pytest.mark.parametrize("difference", ["digest", "commit", "destination"])
    def test_a_competing_publisher_cannot_take_the_version(self, tmp_path, host, difference):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        other, other_plan = competing_build(tmp_path, repo, origin, difference)
        # Interleave the second publisher after the first claimed the version, before it tagged.
        competitor = FakeHost("t")
        refused = []
        upload = host.upload

        def competing(plan, folder, message):
            refused.extend(publish.publish(other_plan, root=other, host=competitor))
            return upload(plan, folder, message)

        host.upload = competing
        assert run(*publish_args(release, excluded, repo, "--yes")) == 0

        assert len(refused) == 1 and "reserved" in refused[0].message
        assert not competitor.uploads and len(host.uploads) == 1
        assert remote_tags(origin) == [TAG, TAG + "^{}"]

    def test_two_builds_that_observed_a_free_version_cannot_both_upload(
        self, tmp_path, monkeypatch
    ):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        problems, plan = publish.check(release, excluded=excluded, root=repo)
        assert not problems
        other, contender = competing_build(tmp_path, repo, origin, "digest")
        hosts = [FakeHost("t"), FakeHost("t")]
        ready = Barrier(2)
        invoke_git = publish._git

        def simultaneous_read(root, *args, **kwargs):
            result = invoke_git(root, *args, **kwargs)
            if args[0] == "ls-remote" and plan.reservation_ref in args:
                assert not result
                ready.wait(timeout=10)
            return result

        monkeypatch.setattr(publish, "_git", simultaneous_read)
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(publish.publish, build, root=root, host=host)
                for build, root, host in zip([plan, contender], [repo, other], hosts, strict=True)
            ]
            results = [future.result() for future in futures]

        assert sorted(len(host.uploads) for host in hosts) == [0, 1]
        winner = results.index([])
        assert results[1 - winner]
        message = hosts[winner].uploads[0][3]
        assert message in git("tag", "-l", "--format=%(contents)", TAG, root=origin)
        assert remote_tags(origin) == [TAG, TAG + "^{}"]

    def test_a_tag_completed_after_the_listing_still_stops_an_upload(self, tmp_path, monkeypatch):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)
        other, winner = competing_build(tmp_path, repo, origin, "digest")
        loser_host, winner_host = FakeHost("t"), FakeHost("t")
        problems, plan = publish.check(release, excluded=excluded, root=repo)
        assert not problems
        invoke_git = publish._git

        def finish_other_publish(root, *args, **kwargs):
            result = invoke_git(root, *args, **kwargs)
            if root == repo and args[0] == "ls-remote" and plan.reservation_ref in args:
                assert not result
                assert publish.publish(winner, root=other, host=winner_host) == []
            return result

        monkeypatch.setattr(publish, "_git", finish_other_publish)
        assert publish.publish(plan, root=repo, host=loser_host)

        assert not loser_host.uploads and len(winner_host.uploads) == 1
        assert remote_tags(origin) == [TAG, TAG + "^{}"]

    def test_the_reservation_uses_the_remotes_push_destination(self, tmp_path, host):
        repo, release, excluded = built(tmp_path)
        fetch = remote(repo)
        push = remote(repo, "write-target")
        git("remote", "set-url", "--push", "origin", str(push), root=repo)
        git("tag", TAG, root=repo)
        git("push", "-q", "origin", f"refs/tags/{TAG}", root=repo)
        git("tag", "-d", TAG, root=repo)

        assert run(*publish_args(release, excluded, repo, "--yes")) == 1
        assert not host.uploads and remote_tags(fetch) == [] and remote_tags(push) == [TAG]

    @pytest.mark.parametrize("taken", [True, False])
    def test_literal_url_reservations_use_the_effective_push_repository(
        self, tmp_path, capsys, host, taken
    ):
        repo, release, excluded = built(tmp_path)
        fetch = remote(repo)
        push = remote(repo, "write=target")
        push_url = push.as_uri().replace("%3D", "=")
        other = remote(repo, "other-target")
        if taken:
            git("tag", TAG, root=repo)
            git("push", "-q", push_url, f"refs/tags/{TAG}", root=repo)
            git("tag", "-d", TAG, root=repo)
        git("config", f"url.{push_url}.pushInsteadOf", fetch.as_uri(), root=repo)
        git("config", f"url.{other.as_uri()}.insteadOf", push_url, root=repo)

        assert run(*publish_args(release, excluded, repo, "--remote", fetch.as_uri(), "--yes")) == (
            1 if taken else 0
        )

        assert remote_tags(fetch) == [] and remote_tags(other) == []
        if taken:
            assert "already a tag" in capsys.readouterr().err
            assert not host.uploads and remote_tags(push) == [TAG]
        else:
            assert len(host.uploads) == 1 and remote_tags(push) == [TAG, TAG + "^{}"]

    def test_a_reservation_can_be_resumed_in_a_fresh_checkout(self, tmp_path, host):
        repo, release, excluded = built(tmp_path)
        origin = remote(repo)

        def interrupt(*args):
            raise KeyboardInterrupt

        host.upload = interrupt
        with pytest.raises(KeyboardInterrupt):
            run(*publish_args(release, excluded, repo, "--yes"))

        other = tmp_path / "retry"
        git("clone", "--no-tags", "-q", str(repo), str(other))
        git("remote", "set-url", "origin", str(origin), root=other)
        problems, plan = publish.check(release, excluded=excluded, root=other)
        assert not problems
        retry = FakeHost("t")
        assert publish.publish(plan, root=other, host=retry) == []

        assert len(retry.uploads) == 1 and remote_tags(origin) == [TAG, TAG + "^{}"]
        assert publish.publish(plan, root=other, host=retry)
        assert len(retry.uploads) == 1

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


def test_the_host_is_built_and_named_without_the_package(monkeypatch):
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)

    host = publish.HuggingFace("hf_test")

    assert host.url("an-org/a-name", "dataset").endswith("/datasets/an-org/a-name")


def test_the_usage_names_each_command(capsys):
    with pytest.raises(SystemExit) as stopped:
        run("--help")

    assert stopped.value.code == 0
    assert "{assemble,build,publish,withdraw,check-card}" in capsys.readouterr().out
