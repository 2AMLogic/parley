"""Publish through the installed Hub client with offline HTTP responses and a real Git remote."""

import hashlib
import json
import threading
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock

import pytest

from release import publish, withdrawals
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
AUDIO = "audio/SE0001/T0001.flac"
ATTRIBUTES = b"*.flac filter=lfs\n"


class OfflineHub:
    """A dataset with immutable trees and a compare-and-swap main ref."""

    def __init__(self, response, width, repo_id=REPO_ID):
        self.response = response
        self.repo_id = repo_id
        self.dataset = f"/datasets/{repo_id}"
        self.api = f"/api{self.dataset}"
        self.stages = {}
        self.lfs_objects = {}
        self.initial = "0" * width
        self.head = self.initial
        self.trees = {self.initial: {".gitattributes": ATTRIBUTES}}
        self.history = {self.initial: (None, "initial commit", "")}
        self.private = False
        self.gated = False
        self.bad_file = None
        self.parent_reads = None
        self.on_verify = None
        self.on_request = None
        self.detect_noop = False
        self.attempted_commits = []
        self.lock = Lock()

    def __call__(self, request):
        path = request.url.path
        assert request.url.host == "huggingface.co"
        authorization = request.headers.get("authorization")
        assert authorization in (None, "Bearer test-hub-token")
        authenticated = authorization is not None
        if self.on_request:
            self.on_request(request)
        if path == "/api/repos/create":
            assert authenticated and request.method == "POST"
            options = json.loads(request.read())
            assert (options["organization"], options["type"]) == ("2AMLogic", "dataset")
            name = options["name"]
            if name == NAME:
                assert options.get("visibility") == "public" or options.get("private") is False
                return self.response(409, json={"url": f"https://huggingface.co{DATASET}"})
            assert name.startswith("parley-staging-")
            assert options.get("visibility") == "private" or options.get("private") is True
            stage_id = f"2AMLogic/{name}"
            stage = OfflineHub(self.response, len(self.initial), stage_id)
            stage.private = True
            stage.bad_file = self.bad_file
            self.stages[stage_id] = stage
            return self.response(200, json={"url": f"https://huggingface.co{stage.dataset}"})
        if path == "/api/repos/delete":
            assert authenticated and request.method == "DELETE"
            options = json.loads(request.read())
            del self.stages[f"{options['organization']}/{options['name']}"]
            return self.response(200, json={})
        for stage in self.stages.copy().values():
            if path.startswith((f"{stage.api}/", f"{stage.dataset}/", f"{stage.dataset}.git/")):
                assert authenticated or request.method == "PUT"
                return stage.serve(request, authenticated)
        return self.serve(request, authenticated)

    def serve(self, request, authenticated):
        path = request.url.path
        lfs = f"{self.dataset}.git/info/lfs/objects"
        if request.method == "PUT" and path.startswith(f"{lfs}/"):
            oid = path.rsplit("/", 1)[-1]
            content = request.read()
            assert hashlib.sha256(content).hexdigest() == oid
            self.lfs_objects[oid] = content
            return self.response(200)
        if request.method == "POST":
            assert authenticated
            payload = request.read()
            if path == f"{lfs}/batch":
                batch = json.loads(payload)
                assert batch["operation"] == "upload"
                return self.response(
                    200,
                    json={
                        "objects": [
                            item
                            | {
                                "actions": {
                                    "upload": {"href": f"https://huggingface.co{lfs}/{item['oid']}"}
                                }
                            }
                            for item in batch["objects"]
                        ]
                    },
                )
            if path == "/api/validate-yaml":
                return self.response(200, json={})
            if path == f"{self.api}/preupload/main":
                ignore_audio = self.trees[self.head].get(".gitignore") == b"*.flac\n"
                return self.response(
                    200,
                    json={
                        "files": [
                            {
                                "path": entry["path"],
                                "uploadMode": "lfs"
                                if entry["path"].endswith(".flac")
                                else "regular",
                                "shouldIgnore": ignore_audio and entry["path"].endswith(".flac"),
                                "oid": self.existing_blob(entry["path"]),
                            }
                            for entry in json.loads(payload)["files"]
                        ]
                    },
                )
            if path == f"{self.api}/commit/main":
                return self.commit(payload)
        if path.startswith(f"{self.api}/revision/"):
            revision = path.removeprefix(f"{self.api}/revision/")
            assert request.method == "GET"
            assert authenticated == (self.private or revision == "main")
            return self.response(
                200,
                json={
                    "id": self.repo_id,
                    "private": self.private,
                    "gated": self.gated,
                    "sha": self.head if revision == "main" else revision,
                },
            )
        if path.startswith(f"{self.api}/tree/"):
            revision = path.removeprefix(f"{self.api}/tree/")
            assert request.url.params["recursive"] == "true"
            if authenticated and revision == self.initial and self.parent_reads:
                self.parent_reads.wait(timeout=10)
            if not authenticated and self.on_verify:
                self.on_verify(revision)
            return self.response(200, json=list(self.entries(revision)))
        if path.startswith(f"{self.api}/commits/"):
            revision = path.removeprefix(f"{self.api}/commits/")
            return self.response(200, json=list(self.commits(revision)))
        if path.startswith(f"{self.dataset}/resolve/"):
            assert authenticated == (self.repo_id != REPO_ID)
            revision, _, file = path.removeprefix(f"{self.dataset}/resolve/").partition("/")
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

    def existing_blob(self, path):
        if not self.detect_noop or path not in self.trees[self.head]:
            return None
        data = self.trees[self.head][path]
        if path.endswith(".flac"):
            return hashlib.sha256(data).hexdigest()
        blob = f"blob {len(data)}\0".encode("ascii") + data
        return hashlib.new("sha256" if len(self.initial) == 64 else "sha1", blob).hexdigest()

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

    def commits(self, revision):
        while revision is not None:
            parent, title, description = self.history[revision]
            yield {
                "id": revision,
                "authors": [{"user": "test-publisher"}],
                "date": "2026-12-22T00:00:00Z",
                "title": title,
                "message": description,
            }
            revision = parent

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
                elif operation["key"] == "lfsFile":
                    content = self.lfs_objects[value["oid"]]
                    assert (value["algo"], value["size"]) == ("sha256", len(content))
                    contents[value["path"]] = content
                else:
                    assert (operation["key"], value["encoding"]) == ("file", "base64")
                    contents[value["path"]] = b64decode(value["content"])
            if self.repo_id != REPO_ID and self.bad_file is not None:
                contents[self.bad_file] = b"different bytes"
            revision = f"{len(self.trees):0{len(self.initial)}x}"
            self.trees[revision] = contents
            self.history[revision] = (
                parent,
                header["value"]["summary"],
                header["value"]["description"],
            )
            self.head = revision
            return self.response(
                200,
                json={
                    "commitOid": self.head,
                    "commitUrl": f"https://huggingface.co{self.dataset}/commit/{self.head}",
                },
            )


@pytest.fixture(params=[40, 64])
def hub(request, monkeypatch):
    pytest.importorskip("huggingface_hub")
    from huggingface_hub import constants
    from huggingface_hub.utils import _http

    # The SDK renamed its HTTP dependency. Mock the one it installed.
    http = getattr(_http, "httpx2", getattr(_http, "httpx", None))
    server = OfflineHub(http.Response, request.param)
    with http.Client(transport=http.MockTransport(server)) as client:
        monkeypatch.setattr(_http, "_GLOBAL_CLIENT", client)
        monkeypatch.setattr(constants, "ENDPOINT", "https://mirror.invalid")
        monkeypatch.setattr(constants, "HF_HUB_DISABLE_XET", True)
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
    assert revision in hub.trees and revision != hub.initial
    assert len(revision) == len(hub.initial)
    contents = hub.trees[revision]
    assert contents[".gitattributes"] == ATTRIBUTES
    assert {
        name: hashlib.sha256(content).hexdigest()
        for name, content in contents.items()
        if name != ".gitattributes"
    } == plan.files
    return revision


def new_build(tmp_path, repo, *, version, audio, excluded=None, first_speaker="S0001"):
    originals, state, fills = example(tmp_path)
    if first_speaker != "S0001":
        speaker = originals / "speakers/S0001.json"
        for path in (speaker, originals / SESSION, originals / "manifest.json"):
            path.write_bytes(path.read_bytes().replace(b"S0001", first_speaker.encode("ascii")))
        speaker.rename(speaker.with_name(f"{first_speaker}.json"))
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
    args, excluded = build_arguments(
        tmp_path, originals, state, fills, register=repo, excluded=excluded
    )
    assert main([str(arg) for arg in args]) == 0
    return plan_for(repo, tmp_path / "release", excluded)


def test_an_ignored_track_leaves_the_previous_release_public(tmp_path, hub):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    first = plan_for(repo, release, excluded)
    host = publish.HuggingFace("test-hub-token")
    assert publish.publish(first, root=repo, host=host) == []
    previous = assert_release_tree(hub, repo, first)
    hub.trees[previous][".gitignore"] = b"*.flac\n"
    original = hub.trees[previous].copy()
    renamed = "audio/renamed.flac"
    plan = new_build(tmp_path / "next", repo, version="0.2.0", audio=renamed)

    for _ in range(2):
        problems = publish.publish(plan, root=repo, host=host)
        assert len(problems) == 1 and f"{renamed}: missing" in problems[0].message
        assert hub.head == previous
        assert hub.trees[hub.head] == original
        assert not remote_ref(origin, plan.tag)
        assert remote_ref(origin, f"parley-pending/{plan.tag}")
        assert not hub.stages

    assert hub.attempted_commits == [hub.initial]
    assert remote_ref(origin, first.tag)


@pytest.mark.parametrize("during", ["staging", "destination preupload", "destination LFS transfer"])
def test_a_withdrawal_during_file_transfer_never_reaches_public_main(tmp_path, hub, during):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    plan = plan_for(repo, release, excluded)
    host = publish.HuggingFace("test-hub-token")

    def withdraw(request):
        path = request.url.path
        if during == "staging":
            withdraw_now = path.startswith(
                "/api/datasets/2AMLogic/parley-staging-"
            ) and path.endswith("/preupload/main")
        elif during == "destination preupload":
            withdraw_now = path == f"{API}/preupload/main"
        else:
            withdraw_now = path.startswith(f"{DATASET}.git/") and request.method == "PUT"
        if withdraw_now:
            hub.on_request = None
            excluded.write_text("S0001\n", encoding="utf-8")

    hub.on_request = withdraw
    problems = publish.publish(plan, root=repo, host=host)

    assert any(problem.step == "withdrawals" and "S0001" in problem.message for problem in problems)
    assert hub.head == hub.initial
    assert "speakers/S0001.json" not in hub.trees[hub.head] and AUDIO not in hub.trees[hub.head]
    assert hub.attempted_commits == [] and not hub.stages
    assert not remote_ref(origin, plan.tag)


def test_a_withdrawal_while_the_release_is_indexed_never_reaches_public_main(
    tmp_path, hub, monkeypatch
):
    repo, release, excluded = built(tmp_path)
    remote(repo)
    plan = plan_for(repo, release, excluded)
    index = publish.speaker_index

    def index_then_withdraw(folder):
        found = index(folder)
        excluded.write_text("S0001\n", encoding="utf-8")
        return found

    monkeypatch.setattr(publish, "speaker_index", index_then_withdraw)
    problems = publish.publish(plan, root=repo, host=publish.HuggingFace("test-hub-token"))

    assert any(problem.step == "withdrawals" and "S0001" in problem.message for problem in problems)
    assert hub.head == hub.initial and hub.attempted_commits == []


def test_a_withdrawal_during_the_public_commit_waits_until_it_has_ended(tmp_path, hub):
    repo, release, excluded = built(tmp_path)
    remote(repo)
    plan = plan_for(repo, release, excluded)
    results: list[list[str]] = []
    recorder = threading.Thread(
        target=lambda: results.append(withdrawals.record(excluded, ["S0001"]))
    )
    during: list[tuple[bool, str]] = []

    def withdraw(request):
        if request.url.path == f"{API}/commit/main":
            hub.on_request = None
            recorder.start()
            recorder.join(timeout=0.5)
            during.append((recorder.is_alive(), excluded.read_text(encoding="utf-8")))

    hub.on_request = withdraw
    publish.publish(plan, root=repo, host=publish.HuggingFace("test-hub-token"))
    recorder.join(timeout=10)

    # While the request was in flight the list did not change; it did once the request ended.
    assert during == [(True, "")]
    assert results == [[]] and excluded.read_text(encoding="utf-8") == "S0001\n"


def test_recording_a_withdrawal_keeps_the_list_and_refuses_a_bad_one(tmp_path):
    excluded = tmp_path / "withdrawn.txt"
    assert "cannot record" in withdrawals.record(excluded, ["S0001"])[0]
    assert not excluded.exists()
    excluded.write_text("S0002", encoding="utf-8")
    assert withdrawals.record(excluded, ["someone"])
    assert withdrawals.record(excluded, ["S0001", "S0002"]) == []
    assert excluded.read_text(encoding="utf-8") == "S0002\nS0001\n"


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
    assert hub.head == hub.initial and hub.attempted_commits == [] and not hub.stages
    assert not remote_ref(origin, plan.tag)


@pytest.mark.parametrize(("private", "gated"), [(True, False), (False, "manual")])
def test_a_nonpublic_destination_is_left_untouched(tmp_path, hub, private, gated):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    plan = plan_for(repo, release, excluded)
    hub.private, hub.gated = private, gated

    problems = publish.publish(plan, root=repo, host=publish.HuggingFace("test-hub-token"))

    assert len(problems) == 1 and "public and ungated" in problems[0].message
    assert hub.head == hub.initial and hub.attempted_commits == []
    assert not remote_ref(origin, plan.tag)


def test_a_track_under_the_hub_cache_path_is_never_silently_dropped(tmp_path, hub):
    repo, _, _ = built(tmp_path)
    origin = remote(repo)
    plan = new_build(
        tmp_path / "new-build", repo, version="0.1.0", audio="audio/.cache/huggingface/track.flac"
    )

    problems = publish.publish(plan, root=repo, host=publish.HuggingFace("test-hub-token"))

    if problems:
        assert len(problems) == 1 and "audio/.cache/huggingface/track.flac" in problems[0].message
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

    assert hub.attempted_commits == [hub.initial, hub.initial]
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


def test_a_delayed_retry_cannot_restore_files_removed_in_a_later_version(
    tmp_path, hub, monkeypatch
):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    older = plan_for(repo, release, excluded)
    newer = new_build(tmp_path / "next", repo, version="0.2.0", audio="audio/renamed.flac")
    other = tmp_path / "other"
    git("clone", "--no-tags", "-q", str(repo), str(other))
    git("remote", "set-url", "origin", str(origin), root=other)
    host = publish.HuggingFace("test-hub-token")
    reserved, resume = Event(), Event()
    reserve = publish._reserve

    def pause_after_reserving(root, plan, *args):
        reservation = reserve(root, plan, *args)
        if root == repo:
            reserved.set()
            assert resume.wait(timeout=10)
        return reservation

    monkeypatch.setattr(publish, "_reserve", pause_after_reserving)
    with ThreadPoolExecutor(max_workers=1) as executor:
        delayed = executor.submit(publish.publish, older, root=repo, host=host)
        try:
            assert reserved.wait(timeout=10)
            assert publish.publish(older, root=other, host=host) == []
            assert publish.publish(newer, root=other, host=host) == []
            current = hub.head
        finally:
            resume.set()
        assert delayed.result(timeout=10)

    older_revision = assert_release_tree(hub, other, older)
    assert hub.attempted_commits == [hub.initial, older_revision]
    assert hub.head == current == assert_release_tree(hub, other, newer)
    assert AUDIO not in hub.trees[current]
    assert remote_ref(origin, older.tag) and remote_ref(origin, newer.tag)


def test_a_delayed_first_upload_checks_withdrawals_against_its_hub_parent(tmp_path, hub):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    older = plan_for(repo, release, excluded)
    newer = new_build(
        tmp_path / "next",
        repo,
        version="0.2.0",
        audio="audio/new.flac",
        excluded=excluded,
        first_speaker="S0003",
    )
    host = publish.HuggingFace("test-hub-token")

    def publish_after_withdrawal(request):
        if request.url.path == f"{API}/revision/main":
            hub.on_request = None
            assert remote_ref(origin, f"parley-pending/{older.tag}")
            excluded.write_text("S0001\n", encoding="utf-8")
            assert publish.publish(newer, root=repo, host=host) == []

    hub.on_request = publish_after_withdrawal
    problems = publish.publish(older, root=repo, host=host)

    assert any(p.step == "withdrawals" and "S0001" in p.message for p in problems)
    assert hub.attempted_commits == [hub.initial]
    assert hub.head == assert_release_tree(hub, repo, newer)
    assert "speakers/S0001.json" not in hub.trees[hub.head] and AUDIO not in hub.trees[hub.head]
    assert remote_ref(origin, newer.tag) and not remote_ref(origin, older.tag)


@pytest.mark.parametrize(
    ("phase", "diagnostic"), [("upload", "upload failed"), ("verify", "cannot verify")]
)
def test_hub_error_diagnostics_never_print_the_write_token(
    tmp_path, hub, monkeypatch, capsys, phase, diagnostic
):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    token = "test-hub-token"
    monkeypatch.setenv(publish.TOKEN, f"{token}\n")

    def fail_request(request):
        if phase == "upload" and request.url.path == f"{API}/commit/main":
            raise ValueError(f"transport error for {request.headers['authorization']!r}")
        if phase == "verify" and request.url.path.startswith(f"{API}/tree/"):
            if "authorization" not in request.headers:
                raise ValueError(f"unexpected secret in the server response: {token!r}")

    hub.on_request = fail_request
    assert (
        main(["publish", str(release), "--root", str(repo), "--excluded", str(excluded), "--yes"])
        == 1
    )

    captured = capsys.readouterr()
    assert diagnostic in captured.err
    assert token not in captured.out + captured.err
    assert not remote_ref(origin, "dataset-v0.0.0")


def test_malformed_write_token_is_refused_before_reserving(tmp_path, hub, monkeypatch, capsys):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    monkeypatch.setenv(publish.TOKEN, "test-hub-token\ninjected")

    assert (
        main(["publish", str(release), "--root", str(repo), "--excluded", str(excluded), "--yes"])
        == 1
    )

    captured = capsys.readouterr()
    assert "HF_TOKEN must contain a single valid bearer token" in captured.err
    assert "test-hub-token" not in captured.out + captured.err
    assert not git("ls-remote", "--tags", str(origin))
    assert not hub.attempted_commits


@pytest.mark.parametrize("interrupt", [False, True])
def test_the_tag_keeps_the_verified_revision_when_main_advances(tmp_path, hub, interrupt):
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
        if interrupt:
            raise KeyboardInterrupt

    hub.on_verify = publish_next
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            publish.publish(first, root=repo, host=host)
        assert not remote_ref(origin, first.tag)

    assert publish.publish(first, root=repo, host=host) == []

    first_revision = assert_release_tree(hub, repo, first)
    assert first_revision != hub.head
    assert assert_release_tree(hub, repo, second) == hub.head
    assert hub.attempted_commits == [hub.initial, first_revision]
    assert remote_ref(origin, first.tag) and remote_ref(origin, second.tag)


def test_an_sdk_noop_does_not_tag_unrelated_hub_history(tmp_path, hub):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    plan = plan_for(repo, release, excluded)
    hub.trees[hub.initial].update({name: (release / name).read_bytes() for name in plan.files})
    hub.detect_noop = True

    problems = publish.publish(plan, root=repo, host=publish.HuggingFace("test-hub-token"))

    assert len(problems) == 1 and "does not record this release's identity" in problems[0].message
    assert not hub.attempted_commits
    assert not remote_ref(origin, plan.tag)


def test_a_retry_rechecks_withdrawals_before_tagging_an_existing_revision(tmp_path, hub):
    repo, release, excluded = built(tmp_path)
    origin = remote(repo)
    plan = plan_for(repo, release, excluded)
    host = publish.HuggingFace("test-hub-token")

    def interrupt_verification(revision):
        raise KeyboardInterrupt

    hub.on_verify = interrupt_verification
    with pytest.raises(KeyboardInterrupt):
        publish.publish(plan, root=repo, host=host)
    hub.on_verify = lambda revision: excluded.write_text("S0001\n", encoding="utf-8")

    problems = publish.publish(plan, root=repo, host=host)

    assert any(p.step == "withdrawals" and "S0001" in p.message for p in problems)
    assert hub.attempted_commits == [hub.initial]
    assert not remote_ref(origin, plan.tag)
