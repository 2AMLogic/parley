"""Publish through the installed Hub client with offline HTTP responses and a real Git remote."""

import hashlib
import json
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import pytest

from release import publish
from release.__main__ import main
from tests.release.support import (
    SESSION,
    build_arguments,
    built,
    example,
    git,
    remote,
    screen,
)
from tests.screening.support import read_json, write_json

NAME = "parley-validation-fixture"
REPO_ID = f"2AMLogic/{NAME}"
DATASET = f"/datasets/{REPO_ID}"
API = f"/api{DATASET}"
INITIAL = "0" * 40
AUDIO = "audio/SE0001/T0001.flac"
ATTRIBUTES = b"*.flac filter=lfs\n"


class OfflineHub:
    """A dataset with immutable trees and a compare-and-swap main ref."""

    def __init__(self, response):
        self.response = response
        self.head = INITIAL
        self.trees = {INITIAL: {".gitattributes": ATTRIBUTES}}
        self.private = False
        self.gated = False
        self.bad_file = None
        self.parent_reads = None
        self.on_verify = None
        self.attempted_commits = []
        self.lock = Lock()

    def __call__(self, request):
        path = request.url.path
        assert request.url.host == "huggingface.co"
        authorization = request.headers.get("authorization")
        assert authorization in (None, "Bearer test-hub-token")
        authenticated = authorization is not None
        if request.method == "POST":
            assert authenticated
            payload = request.read()
            if path == "/api/repos/create":
                options = json.loads(payload)
                assert (options["organization"], options["name"], options["type"]) == (
                    "2AMLogic",
                    NAME,
                    "dataset",
                )
                assert options.get("visibility") == "public" or options.get("private") is False
                return self.response(409, json={"url": f"https://huggingface.co{DATASET}"})
            if path == "/api/validate-yaml":
                return self.response(200, json={})
            if path == f"{API}/preupload/main":
                ignore_audio = self.trees[self.head].get(".gitignore") == b"*.flac\n"
                return self.response(
                    200,
                    json={
                        "files": [
                            {
                                "path": entry["path"],
                                "uploadMode": "regular",
                                "shouldIgnore": ignore_audio and entry["path"].endswith(".flac"),
                            }
                            for entry in json.loads(payload)["files"]
                        ]
                    },
                )
            if path == f"{API}/commit/main":
                return self.commit(payload)
        if path.startswith(f"{API}/revision/"):
            revision = path.removeprefix(f"{API}/revision/")
            assert request.method == "GET"
            assert authenticated == (revision == "main")
            return self.response(
                200,
                json={
                    "id": REPO_ID,
                    "private": self.private,
                    "gated": self.gated,
                    "sha": self.head if revision == "main" else revision,
                },
            )
        if path.startswith(f"{API}/tree/"):
            revision = path.removeprefix(f"{API}/tree/")
            assert request.url.params["recursive"] == "true"
            if authenticated and revision == INITIAL and self.parent_reads:
                self.parent_reads.wait(timeout=10)
            if not authenticated and self.on_verify:
                self.on_verify(revision)
            return self.response(200, json=list(self.entries(revision)))
        if path.startswith(f"{DATASET}/resolve/"):
            assert not authenticated
            revision, _, file = path.removeprefix(f"{DATASET}/resolve/").partition("/")
            content = self.trees[revision][file]
            return self.response(
                200,
                headers={
                    "X-Repo-Commit": revision,
                    "ETag": hashlib.sha1(content).hexdigest(),
                    "Content-Length": str(len(content)),
                },
                content=content if request.method == "GET" else b"",
            )
        raise AssertionError(f"unexpected Hub request: {request.method} {request.url}")

    def entries(self, revision):
        for path, content in self.trees[revision].items():
            entry = {
                "path": path,
                "type": "file",
                "oid": hashlib.sha1(content).hexdigest(),
                "size": len(content),
            }
            if path.endswith(".flac"):
                entry["lfs"] = {
                    "oid": hashlib.sha256(content).hexdigest(),
                    "size": len(content),
                    "pointerSize": 130,
                }
            yield entry

    def commit(self, payload):
        header, *operations = map(json.loads, payload.splitlines())
        assert header["key"] == "header"
        with self.lock:
            parent = header["value"].get("parentCommit")
            self.attempted_commits.append(parent)
            if parent != self.head:
                return self.response(409, json={"error": "The parent revision changed"})
            contents = self.trees[parent].copy()
            for operation in operations:
                value = operation["value"]
                if operation["key"] == "deletedFile":
                    del contents[value["path"]]
                else:
                    assert (operation["key"], value["encoding"]) == ("file", "base64")
                    contents[value["path"]] = b64decode(value["content"])
            if self.bad_file is not None:
                contents[self.bad_file] = b"different bytes"
            self.head = f"{len(self.trees):040x}"
            self.trees[self.head] = contents
            return self.response(
                200,
                json={
                    "commitOid": self.head,
                    "commitUrl": f"https://huggingface.co{DATASET}/commit/{self.head}",
                },
            )


@pytest.fixture
def hub(monkeypatch):
    pytest.importorskip("huggingface_hub")
    from huggingface_hub import constants
    from huggingface_hub.utils import _http

    # The SDK renamed its HTTP dependency. Mock the one it installed.
    http = getattr(_http, "httpx2", getattr(_http, "httpx", None))
    server = OfflineHub(http.Response)
    with http.Client(transport=http.MockTransport(server)) as client:
        monkeypatch.setattr(_http, "_GLOBAL_CLIENT", client)
        monkeypatch.setattr(constants, "ENDPOINT", "https://mirror.invalid")
        monkeypatch.setenv("GIT_COMMITTER_NAME", "Parley tests")
        monkeypatch.setenv("GIT_COMMITTER_EMAIL", "tests@example.invalid")
        yield server


def plan_for(repo, release, excluded):
    problems, plan = publish.check(release, excluded=excluded, root=repo)
    assert not problems
    return plan


def remote_ref(origin, tag):
    return git("ls-remote", "--refs", str(origin), f"refs/tags/{tag}")


def assert_release_tree(hub, repo, plan):
    annotation = git("tag", "--list", "--format=%(contents)", plan.tag, root=repo)
    revision = annotation.splitlines()[-1].removeprefix("Hub revision: ")
    assert revision in hub.trees and revision != INITIAL
    contents = hub.trees[revision]
    assert contents[".gitattributes"] == ATTRIBUTES
    assert {
        name: hashlib.sha256(content).hexdigest()
        for name, content in contents.items()
        if name != ".gitattributes"
    } == plan.files
    return revision


def new_build(tmp_path, repo, *, version, audio):
    originals, state, fills = example(tmp_path)
    session = read_json(originals / SESSION)
    assert session["tracks"][0]["audio"] == AUDIO
    renamed = originals / audio
    renamed.parent.mkdir(parents=True, exist_ok=True)
    (originals / AUDIO).rename(renamed)
    session["tracks"][0]["audio"] = audio
    write_json(originals / SESSION, session)
    manifest = originals / "manifest.json"
    write_json(manifest, read_json(manifest) | {"version": version})
    screen(originals, state, fills)
    args, excluded = build_arguments(tmp_path, originals, state, fills, register=repo)
    assert main([str(arg) for arg in args]) == 0
    return plan_for(repo, tmp_path / "release", excluded)


def test_an_ignored_track_prevents_the_final_tag(tmp_path, hub):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    plan = plan_for(repo, release, excluded)
    hub.trees[INITIAL][".gitignore"] = b"*.flac\n"
    host = publish.HuggingFace("test-hub-token")

    problems = publish.publish(plan, root=repo, host=host)

    assert len(problems) == 1 and f"{AUDIO}: missing" in problems[0].message
    assert not remote_ref(origin, plan.tag)
    assert remote_ref(origin, f"parley-pending/{plan.tag}")
    assert git("tag", "--list", root=repo) == ""
    assert AUDIO not in hub.trees[hub.head]


@pytest.mark.parametrize("bad_file", ["manifest.json", AUDIO, "unexpected.txt"])
def test_a_changed_or_extra_hosted_file_prevents_the_final_tag(tmp_path, hub, bad_file):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    plan = plan_for(repo, release, excluded)
    hub.bad_file = bad_file

    problems = publish.publish(plan, root=repo, host=publish.HuggingFace("test-hub-token"))

    assert len(problems) == 1
    assert bad_file in problems[0].message
    assert ("unexpected" if bad_file == "unexpected.txt" else "SHA-256 differs") in problems[
        0
    ].message
    assert not remote_ref(origin, plan.tag)


@pytest.mark.parametrize(("private", "gated"), [(True, False), (False, "manual")])
def test_a_nonpublic_destination_is_left_untouched(tmp_path, hub, private, gated):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    plan = plan_for(repo, release, excluded)
    hub.private, hub.gated = private, gated

    problems = publish.publish(plan, root=repo, host=publish.HuggingFace("test-hub-token"))

    assert len(problems) == 1 and "public and ungated" in problems[0].message
    assert hub.head == INITIAL and hub.attempted_commits == []
    assert not remote_ref(origin, plan.tag)


def test_a_track_under_the_hub_cache_path_is_never_silently_dropped(tmp_path, hub):
    repo, _, _ = built(tmp_path)
    origin = remote(repo)
    plan = new_build(
        tmp_path / "new-build", repo, version="0.1.0", audio="audio/.cache/huggingface/track.flac"
    )

    problems = publish.publish(plan, root=repo, host=publish.HuggingFace("test-hub-token"))

    # Some versions reject this Git path in CommitOperationAdd. If accepted, it must
    # be part of the published revision even though upload_folder used to filter it.
    if problems:
        assert "audio/.cache/huggingface/track.flac" in problems[0].message
        assert not hub.attempted_commits
        assert not remote_ref(origin, plan.tag)
    else:
        assert remote_ref(origin, plan.tag)
        assert_release_tree(hub, repo, plan)


def test_two_versions_replacing_one_dataset_cannot_commit_over_a_stale_parent(tmp_path, hub):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    first = plan_for(repo, release, excluded)
    second = new_build(tmp_path / "new-build", repo, version="0.2.0", audio="audio/renamed.flac")
    hub.parent_reads = Barrier(2)

    def send(plan):
        return publish.publish(plan, root=repo, host=publish.HuggingFace("test-hub-token"))

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(send, (first, second)))

    assert hub.attempted_commits == [INITIAL, INITIAL]
    winner, loser = (first, second) if not results[0] else (second, first)
    assert sum(not problems for problems in results) == 1
    assert (
        "parent revision changed" in next(problems for problems in results if problems)[0].message
    )
    assert remote_ref(origin, winner.tag) and not remote_ref(origin, loser.tag)
    published = assert_release_tree(hub, repo, winner)
    assert published == hub.head

    assert send(loser) == []

    assert hub.attempted_commits[-1] == published
    assert remote_ref(origin, loser.tag)
    assert assert_release_tree(hub, repo, loser) == hub.head
    assert set(winner.files) - set(hub.trees[hub.head])
    assert assert_release_tree(hub, repo, winner) == published


def test_the_tag_keeps_the_verified_revision_when_main_advances(tmp_path, hub):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    first = plan_for(repo, release, excluded)
    second = new_build(tmp_path / "next", repo, version="0.2.0", audio="audio/renamed.flac")
    host = publish.HuggingFace("test-hub-token")

    def publish_next(revision):
        hub.on_verify = None
        assert not remote_ref(origin, first.tag)
        assert hub.head == revision
        assert publish.publish(second, root=repo, host=host) == []

    hub.on_verify = publish_next
    assert publish.publish(first, root=repo, host=host) == []

    assert assert_release_tree(hub, repo, first) != hub.head
    assert assert_release_tree(hub, repo, second) == hub.head
    assert remote_ref(origin, first.tag) and remote_ref(origin, second.tag)
