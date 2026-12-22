"""The worked example session goes through ingest: originals kept, copies made, segments saved."""

import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
import soundfile as sf

from ingest import pipeline
from ingest.pipeline import IngestError, ingest_session, main
from schema.check import check_manifests, load_schema
from schema.check import main as check_dataset
from tests.ingest.support import (
    ACTIVE,
    LANGUAGES,
    SECONDS,
    SESSION,
    T1,
    T2,
    TOLERANCE,
    flags,
    killed,
    no_hard_links,
    open_files_stay,
    permissions,
    spans,
    umask,
    upload,
)
from tests.schema.support import EXAMPLE, REPO, read, write

HARD_LINKS = pytest.mark.parametrize("hard_links", [True, False], ids=["links", "no links"])
# Whether the store removes a file that is open. Linux and macOS do, and Windows does not.
OPEN_FILES = pytest.mark.parametrize(
    "removable", [True, False], ids=["open files can be removed", "open files stay"]
)
ORIGINALS = {T1: "T0001.flac", T2: "T0002.wav"}
SESSION_LOCK = Path("audio", "SE0001", ".ingest.lock")
# An ingest that gets as far as storing the first original, inside its turn, and stays there.
STALLED = """
import sys, time
from ingest import audio, pipeline


def stall(*_):
    print("storing", flush=True)
    time.sleep(600)


audio.store_originals = stall
pipeline.main(sys.argv[1:])
"""
RELEASE_TRACK_FIELDS = (
    "id",
    "speaker",
    "audio",
    "codec",
    "sample_rate",
    "channels",
    "duration",
    "provenance",
)


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    """The example upload, the store ingest wrote, and the result it returned."""
    root = tmp_path_factory.mktemp("example")
    metadata = upload(root / "upload")
    store = root / "store"
    return metadata, store, ingest_session(metadata, store)


def tracks(result):
    return {track["id"]: track for track in result["tracks"]}


def contents(store):
    """Every directory and file under ``store``, and the bytes of each file."""
    return {
        str(path.relative_to(store)): path.read_bytes() if path.is_file() else None
        for path in store.rglob("*")
    }


class TestExampleSession:
    def test_the_originals_are_kept_byte_for_byte(self, run):
        metadata, store, result = run

        for track_id, name in ORIGINALS.items():
            original = tracks(result)[track_id]["original"]
            uploaded = (metadata.parent / name).read_bytes()
            assert (store / original["audio"]).read_bytes() == uploaded
            assert original["sha256"] == hashlib.sha256(uploaded).hexdigest()

    def test_the_original_keeps_what_the_upload_was(self, run):
        _, _, result = run

        assert tracks(result)[T2]["original"]["sample_rate"] == 48000
        assert tracks(result)[T2]["original"]["channels"] == 1
        assert tracks(result)[T2]["original"]["duration"] == SECONDS[T2]

    def test_each_copy_is_mono_16_khz_flac(self, run):
        _, store, result = run

        for track in result["tracks"]:
            info = sf.info(store / track["audio"])
            assert (info.format, info.subtype) == ("FLAC", "PCM_16")
            assert (info.channels, info.samplerate) == (1, 16000)
            assert (track["codec"], track["channels"], track["sample_rate"]) == ("flac", 1, 16000)
            assert track["duration"] == pytest.approx(info.frames / 16000, abs=0.001)
            assert track["duration"] == SECONDS[track["id"]]

    def test_an_original_and_its_copy_share_the_prefix_of_their_track(self, run):
        _, _, result = run

        assert tracks(result)[T1]["audio"] == "audio/SE0001/T0001/normalised.flac"
        assert tracks(result)[T1]["original"]["audio"] == "audio/SE0001/T0001/original.flac"
        assert tracks(result)[T2]["audio"] == "audio/SE0001/T0002/normalised.flac"
        assert tracks(result)[T2]["original"]["audio"] == "audio/SE0001/T0002/original.wav"

    def test_the_result_is_saved_as_json(self, run):
        _, store, result = run

        assert read(store / "ingest" / "SE0001.json") == result
        assert result["ingest_version"] == 1

    def test_the_segments_are_the_generated_intervals(self, run):
        _, _, result = run

        for track_id, expected in ACTIVE.items():
            found = spans(result, track_id)
            assert len(found) == len(expected)
            for (start, end), (active_from, active_to) in zip(found, expected, strict=True):
                assert start == pytest.approx(active_from, abs=TOLERANCE)
                assert end == pytest.approx(active_to, abs=TOLERANCE)

    def test_a_segment_names_its_track_speaker_and_language(self, run):
        _, _, result = run
        speakers = {track["id"]: track["speaker"] for track in SESSION["tracks"]}

        assert [segment["id"] for segment in result["segments"]] == ["SG0001", "SG0002", "SG0003"]
        assert [segment["track"] for segment in result["segments"]] == [T1, T2, T1]
        for segment in result["segments"]:
            assert set(segment) == {"id", "track", "speaker", "language", "start", "end"}
            assert segment["speaker"] == speakers[segment["track"]]
            assert segment["language"] == LANGUAGES[segment["track"]]

    def test_a_segment_lies_inside_its_track_and_clear_of_its_neighbours(self, run):
        _, _, result = run

        for track in result["tracks"]:
            previous = 0.0
            for start, end in spans(result, track["id"]):
                assert previous <= start < end <= track["duration"]
                assert (round(start, 3), round(end, 3)) == (start, end)
                previous = end

    def test_the_licence_and_provenance_stay_with_the_audio(self, run):
        _, _, result = run

        assert (result["session"], result["licence"]) == ("SE0001", "CC-BY-4.0")
        assert tracks(result)[T1]["provenance"] == ["human:S0001"]
        assert tracks(result)[T2]["provenance"] == ["human:S0002"]

    def test_a_clean_pair_has_no_flags(self, run):
        _, _, result = run

        assert result["qc"]["status"] == "clean"
        assert (flags(result, T1), flags(result, T2)) == ([], [])

    def test_its_segments_complete_a_release_that_passes_the_dataset_check(self, run, tmp_path):
        _, _, result = run
        release = tmp_path / "release"
        shutil.copytree(EXAMPLE, release)
        session = read(release / "sessions" / "SE0001.json")
        recording = {track["id"]: track["recording"] for track in session["tracks"]}
        session["tracks"] = [
            {**{name: track[name] for name in RELEASE_TRACK_FIELDS}, "recording": recording[tid]}
            for tid, track in tracks(result).items()
        ]
        session["segments"] = [
            {
                **segment,
                "transcript": {
                    "text": f"FIXTURE-TRANSCRIPT-{number}",
                    "provenance": ["human:R0007"],
                    "review": {"status": "unreviewed"},
                },
                "translation": {
                    "language": "es" if segment["language"] == "en" else "en",
                    "text": f"FIXTURE-TRANSLATION-{number}",
                    "provenance": ["human:R0007"],
                    "review": {"status": "unreviewed"},
                },
            }
            for number, segment in enumerate(result["segments"], start=1)
        ]
        write(release, "sessions/SE0001.json", session)

        checked = check_manifests([release / "manifest.json"])

        assert checked.problems == []
        assert (checked.sessions, checked.speakers) == (1, 2)
        assert check_dataset([str(release)]) == 0  # python -m schema.check <release>


class TestAlignment:
    def test_segment_ids_follow_the_session_clock(self, tmp_path):
        # T0002 started 10 s before T0001, so its only segment is the first of the session.
        result = ingest_session(upload(tmp_path / "upload", offsets={T1: 10.0, T2: 0.0}), tmp_path)

        assert [segment["track"] for segment in result["segments"]] == [T2, T1, T1]
        assert [segment["id"] for segment in result["segments"]] == ["SG0001", "SG0002", "SG0003"]

    def test_times_stay_relative_to_the_track(self, tmp_path):
        shifted = ingest_session(
            upload(tmp_path / "a", offsets={T1: 10.0, T2: 0.0}), tmp_path / "x"
        )
        together = ingest_session(upload(tmp_path / "b"), tmp_path / "y")

        assert spans(shifted, T1) == spans(together, T1)
        assert [track["offset"] for track in shifted["tracks"]] == [10.0, 0.0]
        assert [track["offset"] for track in together["tracks"]] == [0.0, 0.0]


class TestRunningAgain:
    def test_the_same_upload_gives_the_same_result(self, tmp_path):
        metadata = upload(tmp_path / "upload")

        assert ingest_session(metadata, tmp_path / "store") == ingest_session(
            metadata, tmp_path / "store"
        )

    def test_a_stored_original_is_never_replaced_by_a_different_file(self, tmp_path):
        metadata = upload(tmp_path / "upload")
        result = ingest_session(metadata, tmp_path / "store")
        stored = tmp_path / "store" / tracks(result)[T1]["original"]["audio"]
        kept = stored.read_bytes()
        upload(tmp_path / "upload", {T1: ([0.1, -0.1] * 16000, 16000)})

        with pytest.raises(IngestError, match="T0001.*already holds a different original"):
            ingest_session(metadata, tmp_path / "store")
        assert stored.read_bytes() == kept

    @OPEN_FILES
    def test_a_conflict_on_the_second_track_adds_nothing_to_the_store(
        self, tmp_path, monkeypatch, removable
    ):
        if not removable:
            open_files_stay(monkeypatch)
        metadata = upload(tmp_path / "upload")
        store = tmp_path / "store"
        stored = store / "audio" / "SE0001" / T2 / "original.wav"
        stored.parent.mkdir(parents=True)
        stored.write_bytes(b"an earlier upload")

        with pytest.raises(IngestError, match="T0002.*already holds a different original"):
            ingest_session(metadata, store)
        assert stored.read_bytes() == b"an earlier upload"
        assert [path for path in store.rglob("*") if path.is_file()] == [stored]

    def test_an_original_in_another_format_on_the_second_track_adds_nothing(self, tmp_path):
        metadata = upload(tmp_path / "upload")  # T0002 is uploaded as WAV
        store = tmp_path / "store"
        stored = store / "audio" / "SE0001" / T2 / "original.flac"
        stored.parent.mkdir(parents=True)
        sf.write(stored, [0.1, -0.1] * 8000, 16000)
        before = contents(store)

        with pytest.raises(IngestError, match=r"T0002.original\.flac: already holds a different"):
            ingest_session(metadata, store)
        assert contents(store) == before

    def test_a_track_uploaded_again_in_another_format_changes_nothing(self, tmp_path):
        store = tmp_path / "store"
        ingest_session(upload(tmp_path / "upload"), store)
        before = contents(store)
        again = upload(tmp_path / "upload", change=put(("tracks", 1, "audio"), "again.flac"))
        sf.write(again.parent / "again.flac", [0.1, -0.1] * 8000, 16000)

        with pytest.raises(IngestError, match=r"T0002.original\.wav: already holds a different"):
            ingest_session(again, store)
        assert contents(store) == before

    def test_a_store_without_hard_links_is_ingested_and_ingested_again(self, tmp_path, monkeypatch):
        metadata = upload(tmp_path / "upload")
        expected = ingest_session(metadata, tmp_path / "expected")
        store = tmp_path / "store"
        no_hard_links(monkeypatch)

        assert ingest_session(metadata, store) == expected
        assert contents(store) == contents(tmp_path / "expected")
        assert ingest_session(metadata, store) == expected
        assert contents(store) == contents(tmp_path / "expected")

    def test_a_store_that_keeps_open_files_is_ingested_and_ingested_again(
        self, tmp_path, monkeypatch
    ):
        # Such a store ends up with the files of any other: no lock file is left in it.
        metadata = upload(tmp_path / "upload")
        expected = ingest_session(metadata, tmp_path / "expected")
        store = tmp_path / "store"
        open_files_stay(monkeypatch)

        assert ingest_session(metadata, store) == expected
        assert contents(store) == contents(tmp_path / "expected")
        assert ingest_session(metadata, store) == expected
        assert contents(store) == contents(tmp_path / "expected")

    def test_interrupted_publication_without_links_can_be_retried(self, tmp_path, monkeypatch):
        metadata = upload(tmp_path / "upload")
        store = tmp_path / "store"
        no_hard_links(monkeypatch)
        original = store / "audio" / "SE0001" / T1 / "original.flac"

        def interrupt(copy, destination):
            assert destination == original
            assert copy.read_bytes() == (metadata.parent / ORIGINALS[T1]).read_bytes()
            assert not original.exists()
            raise KeyboardInterrupt

        with monkeypatch.context() as patch:
            patch.setattr(pipeline.audio, "_rename_noreplace", interrupt)
            with pytest.raises(KeyboardInterrupt):
                ingest_session(metadata, store)
        assert not any(path.is_file() for path in store.rglob("*"))

        expected_store = tmp_path / "expected"
        assert ingest_session(metadata, store) == ingest_session(metadata, expected_store)
        assert contents(store) == contents(expected_store)

    @HARD_LINKS
    def test_an_original_has_the_permissions_of_the_other_stored_files(
        self, tmp_path, monkeypatch, hard_links
    ):
        if not hard_links:
            no_hard_links(monkeypatch)
        metadata = upload(tmp_path / "upload")
        store = tmp_path / "store"

        with umask(0o027):  # the group reads the store, others do not
            ingest_session(metadata, store)
            (tmp_path / "new").write_bytes(b"made the usual way")

        stored = {
            str(path.relative_to(store)): permissions(path)
            for path in store.rglob("*")
            if path.is_file()
        }
        assert len(stored) == 5  # two originals, two copies and the result
        assert stored == dict.fromkeys(stored, permissions(tmp_path / "new"))
        assert permissions(tmp_path / "new") == 0o640

    @OPEN_FILES
    @pytest.mark.parametrize("timeout", [False, True], ids=["publication conflict", "lock timeout"])
    def test_a_standalone_second_track_writer_keeps_the_refused_pair_out(
        self, tmp_path, monkeypatch, timeout, removable
    ):
        if not removable:
            open_files_stay(monkeypatch)
        winner = upload(tmp_path / "winner")
        contender = upload(
            tmp_path / "contender",
            {T1: ([0.25, -0.25] * 8000, 16000)},
            change=put(("tracks", 1, "audio"), "other.flac"),
        )
        sf.write(contender.parent / "other.flac", [0.1, -0.1] * 8000, 16000)
        store = tmp_path / "store"
        source = winner.parent / ORIGINALS[T2]
        destination = store / "audio" / "SE0001" / T2 / "original.wav"
        publishing, resume = Event(), Event()
        publish = pipeline.audio._put_in_place
        take = pipeline.audio._take

        def pause_writer(copy, target):
            if target == destination:
                publishing.set()
                assert resume.wait(10)
            publish(copy, target)

        def take_lock(path):
            descriptor = take(path)
            if descriptor is None and path == destination.parent / ".original.lock" and not timeout:
                resume.set()
            return descriptor

        with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
            patch.setattr(pipeline.audio, "_put_in_place", pause_writer)
            patch.setattr(pipeline.audio, "_take", take_lock)
            if timeout:
                patch.setattr(pipeline.audio, "LOCK_WAIT", 0)
            writer = pool.submit(pipeline.audio.store_original, source, destination)
            try:
                assert publishing.wait(10)
                reason = "another ingest still holds" if timeout else "already holds a different"
                with pytest.raises(IngestError, match=f"T0002.*{reason}"):
                    ingest_session(contender, store)
            finally:
                resume.set()
            assert writer.result() == pipeline.audio.sha256(source)

        assert [path for path in store.rglob("*") if path.is_file()] == [destination]
        assert destination.read_bytes() == source.read_bytes()
        expected_store = tmp_path / "expected"
        assert ingest_session(winner, store) == ingest_session(winner, expected_store)
        assert contents(store) == contents(expected_store)

    @HARD_LINKS
    def test_concurrent_uploads_keep_only_the_winning_pair(self, tmp_path, monkeypatch, hard_links):
        winner = upload(tmp_path / "winner")

        def different_pair(metadata):
            metadata["tracks"][0]["id"] = "T0003"
            metadata["tracks"][1]["audio"] = "other.flac"

        contender = upload(tmp_path / "contender", change=different_pair)
        sf.write(contender.parent / "other.flac", [0.1, -0.1] * 8000, 16000)
        expected_store = tmp_path / "expected"
        expected = ingest_session(winner, expected_store)
        store = tmp_path / "shared"
        publishing = Event()
        resume = Event()
        link = pipeline.audio.os.link if hard_links else no_hard_links(monkeypatch)

        def pause_before_second_original(source, destination):
            if destination.name == "original.wav":
                publishing.set()
                assert resume.wait(10)
            return link(source, destination)

        monkeypatch.setattr(pipeline.audio.os, "link", pause_before_second_original)
        # Release the first writer when the contender hits its lock, or when an
        # uncoordinated contender finishes. Neither order depends on a sleep.
        lock = pipeline.audio.lock_descriptor

        def observe_contention(descriptor, **how):
            if publishing.is_set() and (store / SESSION_LOCK).exists():
                resume.set()
            return lock(descriptor, **how)

        monkeypatch.setattr(pipeline.audio, "lock_descriptor", observe_contention)
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(ingest_session, winner, store)
            try:
                assert publishing.wait(10)
                with pytest.raises(IngestError, match=r"T0002.original\.wav: already holds"):
                    ingest_session(contender, store)
            finally:
                resume.set()
            assert first.result() == expected

        assert contents(store) == contents(expected_store)
        assert ingest_session(winner, store) == expected
        assert contents(store) == contents(expected_store)


def command(metadata, store):
    """Ingest through the command, in a process of its own. One that waits on fails the test."""
    return subprocess.run(
        [sys.executable, "-m", "ingest", str(metadata), "--out", str(store)],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


class TestARunThatDied:
    """An ingest that was killed in its turn leaves a lock file. It does not hold up the next."""

    def test_lock_files_left_behind_do_not_stop_an_ingest(self, tmp_path):
        metadata = upload(tmp_path / "upload")
        ingest_session(metadata, tmp_path / "expected")
        store = tmp_path / "store"
        for left in (
            SESSION_LOCK,
            *(Path("audio", "SE0001", t, ".original.lock") for t in (T1, T2)),
        ):
            (store / left).parent.mkdir(parents=True, exist_ok=True)
            (store / left).write_bytes(b"")

        done = command(metadata, store)

        assert (done.returncode, done.stderr) == (0, "")
        assert contents(store) == contents(tmp_path / "expected")

    @pytest.mark.parametrize("how", ["SIGTERM", "SIGKILL"])
    def test_the_same_command_ingests_after_the_first_was_killed(self, tmp_path, how):
        metadata = upload(tmp_path / "upload")
        ingest_session(metadata, tmp_path / "expected")
        store = tmp_path / "store"

        killed(STALLED, metadata, "--out", store, how=how)
        assert [path for path in store.rglob("*") if path.is_file()] == [store / SESSION_LOCK]
        done = command(metadata, store)

        assert (done.returncode, done.stderr) == (0, "")
        assert contents(store) == contents(tmp_path / "expected")

    def test_an_ingest_that_cannot_take_its_turn_says_so_and_stores_nothing(
        self, tmp_path, monkeypatch, capsys
    ):
        metadata = upload(tmp_path / "upload")
        expected = ingest_session(metadata, tmp_path / "expected")
        store = tmp_path / "store"
        (store / SESSION_LOCK).parent.mkdir(parents=True)
        monkeypatch.setattr(pipeline.audio, "LOCK_WAIT", 0.2)

        with pipeline.audio.exclusive(store / SESSION_LOCK):  # an ingest that is still running
            assert main([str(metadata), "--out", str(store)]) == 1
            assert [path for path in store.rglob("*") if path.is_file()] == [store / SESSION_LOCK]
        printed = capsys.readouterr()
        assert printed.out == ""
        assert re.search(
            r"\.ingest\.lock: another ingest still holds this lock after 0\.2 s", printed.err
        )

        assert ingest_session(metadata, store) == expected
        assert contents(store) == contents(tmp_path / "expected")

    def test_a_store_that_cannot_lock_a_file_is_refused(self, tmp_path, monkeypatch, capsys):
        metadata = upload(tmp_path / "upload")
        store = tmp_path / "store"

        def no_locks(descriptor, **how):
            raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))

        monkeypatch.setattr(pipeline.audio, "lock_descriptor", no_locks)

        assert main([str(metadata), "--out", str(store)]) == 1
        assert re.search(r"\.ingest\.lock: the store needs file locks", capsys.readouterr().err)
        assert [path for path in store.rglob("*") if path.is_file()] == [store / SESSION_LOCK]


def drop(path):
    def change(metadata):
        target = metadata
        for step in path[:-1]:
            target = target[step]
        del target[path[-1]]

    return change


def put(path, value):
    def change(metadata):
        target = metadata
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = value

    return change


REFUSED = [
    ("no language is given", drop(("tracks", 0, "language")), r"\$\.tracks\[0\]\.language"),
    ("a language is neither", put(("tracks", 1, "language"), "fr"), r"\$\.tracks\[1\]\.language"),
    ("a track carries a name", put(("tracks", 0, "name"), "Ana"), r"\$\.tracks\[0\]\.name"),
    ("the session id is not one", put(("session",), "SE1"), r"\$\.session"),
    ("the licence is not accepted", put(("licence",), "CC-BY-NC-4.0"), r"\$\.licence"),
    ("a speaker is not a code", put(("tracks", 0, "speaker"), "Ana"), r"\$\.tracks\[0\]\.speaker"),
    ("both tracks are one speaker", put(("tracks", 1, "speaker"), "S0001"), r"\$\.tracks"),
    ("both tracks have one id", put(("tracks", 1, "id"), "T0001"), r"\$\.tracks"),
    ("there is one track", lambda m: m["tracks"].pop(), r"\$\.tracks"),
    ("an offset is not a number", put(("tracks", 0, "offset"), "late"), r"\$\.tracks\[0\]\.offset"),
    ("the audio is not there", put(("tracks", 0, "audio"), "gone.wav"), r"gone\.wav"),
    ("the audio points upward", put(("tracks", 0, "audio"), "../T0001.flac"), r"is not a path"),
    ("both tracks are one file", put(("tracks", 1, "audio"), "T0001.flac"), r"\$\.tracks: both"),
    (
        "both tracks are one file under two spellings",
        put(("tracks", 1, "audio"), "./T0001.flac"),
        r"\$\.tracks: both",
    ),
]


class TestRefusedUploads:
    @pytest.mark.parametrize(
        ("change", "problem"), [case[1:] for case in REFUSED], ids=[case[0] for case in REFUSED]
    )
    def test_it_is_refused_and_nothing_is_stored(self, tmp_path, change, problem):
        metadata = upload(tmp_path / "upload", change=change)

        with pytest.raises(IngestError, match=problem):
            ingest_session(metadata, tmp_path / "store")
        assert not (tmp_path / "store").exists()

    def test_audio_that_cannot_be_decoded_is_refused(self, tmp_path):
        metadata = upload(tmp_path / "upload")
        (metadata.parent / ORIGINALS[T2]).write_text("not audio", encoding="utf-8")

        with pytest.raises(IngestError, match=r"T0002\.wav"):
            ingest_session(metadata, tmp_path / "store")
        assert not (tmp_path / "store").exists()

    def test_a_fault_found_only_on_the_second_track_stores_nothing_of_the_first(self, tmp_path):
        metadata = upload(tmp_path / "upload")
        sf.write(metadata.parent / ORIGINALS[T2], [0.0, float("inf"), 0.1], 48000, subtype="FLOAT")

        with pytest.raises(IngestError, match=r"T0002\.wav.*not finite"):
            ingest_session(metadata, tmp_path / "store")
        assert not (tmp_path / "store").exists()

    def test_metadata_that_is_not_json_is_refused(self, tmp_path):
        metadata = tmp_path / "upload.json"
        metadata.write_text('{"session": "SE0001", "session": "SE0002"}', encoding="utf-8")

        with pytest.raises(IngestError, match="duplicate key"):
            ingest_session(metadata, tmp_path / "store")


class TestCommand:
    def test_it_ingests_the_example_and_says_so(self, tmp_path, capsys):
        metadata = upload(tmp_path / "upload")

        assert main([str(metadata), "--out", str(tmp_path / "store")]) == 0

        printed = capsys.readouterr().out
        assert "SE0001: 3 segments on 2 tracks, clean" in printed
        assert str(tmp_path / "store" / "ingest" / "SE0001.json") in printed

    def test_a_refused_upload_exits_1_and_names_the_problem(self, tmp_path, capsys):
        metadata = upload(tmp_path / "upload", change=drop(("tracks", 0, "language")))

        assert main([str(metadata), "--out", str(tmp_path / "store")]) == 1
        assert "$.tracks[0].language" in capsys.readouterr().err

    def test_it_runs_as_a_module(self, tmp_path):
        metadata = upload(tmp_path / "upload")

        done = subprocess.run(
            [sys.executable, "-m", "ingest", str(metadata), "--out", str(tmp_path / "store")],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        )

        assert (done.returncode, done.stderr) == (0, "")
        saved = json.loads(Path(tmp_path / "store" / "ingest" / "SE0001.json").read_text("utf-8"))
        assert saved["qc"]["status"] == "clean"


class TestTheFormatItShares:
    """Ingest names things the way the dataset format does, so its segments fit a release."""

    def test_identifiers_languages_and_licences_are_the_schema_s(self):
        common = load_schema("common")["$defs"]

        for name, pattern in (
            ("session_id", pipeline.SESSION_ID),
            ("track_id", pipeline.TRACK_ID),
            ("speaker_code", pipeline.SPEAKER_CODE),
            ("segment_id", re.compile(r"SG[0-9]{4}")),
        ):
            assert common[name]["pattern"] == f"^{pattern.pattern}$"
        assert pipeline.segment_id(7) == "SG0007"
        assert list(pipeline.LANGUAGES) == common["language"]["enum"]
        assert list(pipeline.LICENCES) == common["licence"]["enum"]
