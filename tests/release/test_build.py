"""The dry run: a complete release from the example, no network, nothing left when a gate fails."""

import socket
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf

from release import record
from release.__main__ import main
from screening.apply import MASK
from screening.screen import screen_release
from screening.state import EXCLUDED, MASKED, load_state, save_state, state_path
from tests.release.support import OUT, REPO, arguments, build_arguments, files, leftovers
from tests.screening.support import (
    DEFAULT_SEGMENTS,
    PICKUP,
    kept,
    read_audio,
    read_json,
    resolve,
    session,
    write_audio,
    write_fills,
    write_json,
    write_release,
)

GATES = ("schema", "screening", "sources", "withdrawals", "audio")
RELEASE = [
    "ATTRIBUTION.md",
    "LICENSE",
    "README.md",
    "audio/SE0001/T0001.flac",
    "audio/SE0001/T0002.wav",
    "manifest.json",
    "sessions/SE0001.json",
    "speakers/S0001.json",
    "speakers/S0002.json",
]
RECORDS = ["manifest.json", "sessions/SE0001.json", "speakers/S0001.json", "speakers/S0002.json"]


def run(*argv):
    return main([str(arg) for arg in argv])


def summary(count, out):
    return f"{count} problem{'' if count == 1 else 's'} found; nothing is left at {out}"


def break_schema(args, excluded):
    """A speaker whom the records put in two splits."""
    path = args[1] / "speakers" / "S0002.json"
    write_json(path, read_json(path) | {"split": "dev"})


def break_screening(args, excluded):
    """A session whose review record is gone."""
    (args[3] / "SE0001.json").unlink()


def break_sources(args, excluded):
    args += ["--source", "paracrawl"]


def break_withdrawals(args, excluded):
    excluded.write_text("S0001\n", encoding="utf-8")


def break_audio(args, excluded):
    """A track shorter than its record says, replaced after screening."""
    path = args[1] / "audio" / "SE0001" / "T0002.wav"
    data, rate = read_audio(path)
    write_audio(path, data[: 5 * rate], rate)


BREAK = {
    "schema": break_schema,
    "screening": break_screening,
    "sources": break_sources,
    "withdrawals": break_withdrawals,
    "audio": break_audio,
}


class TestDryRun:
    def test_the_example_session_builds_a_complete_release(self, tmp_path, capsys):
        args, _ = arguments(tmp_path)

        assert run(*args) == 0

        out = tmp_path / OUT
        assert files(out) == RELEASE
        assert leftovers(tmp_path) == []
        captured = capsys.readouterr()
        passed = out.with_name(out.name + record.PASSED)
        assert captured.out == (
            f"OK: release built at {out}; its pass record is at {passed}; it is not published\n"
        )
        assert captured.err == ""

    def test_every_record_is_written_with_its_splits_and_texts(self, tmp_path):
        args, _ = arguments(tmp_path)
        assert run(*args) == 0

        out, originals = tmp_path / OUT, args[1]
        for name in RECORDS:
            assert read_json(out / name) == read_json(originals / name)
        manifest = read_json(out / "manifest.json")
        session = read_json(out / "sessions/SE0001.json")
        assert [item["id"] for item in manifest["items"]] == ["SE0001"]
        assert manifest["items"][0]["split"] == session["split"] == "train"
        assert [(s["code"], s["split"]) for s in session["speakers"]] == [
            ("S0001", "train"),
            ("S0002", "train"),
        ]
        for code in ("S0001", "S0002"):
            speaker = read_json(out / "speakers" / f"{code}.json")
            assert (speaker["code"], speaker["split"]) == (code, "train")
        assert [s["transcript"]["text"] for s in session["segments"]] == [
            "TRANSCRIPT-PLACEHOLDER-1",
            "TRANSCRIPT-PLACEHOLDER-2",
        ]
        assert [s["translation"]["text"] for s in session["segments"]] == [
            "TRANSLATION-PLACEHOLDER-1",
            "TRANSLATION-PLACEHOLDER-2",
        ]

    def test_every_track_is_written_as_its_record_describes_it(self, tmp_path):
        args, _ = arguments(tmp_path)
        assert run(*args) == 0

        out, originals = tmp_path / OUT, args[1]
        for track in read_json(out / "sessions/SE0001.json")["tracks"]:
            info = sf.info(str(out / track["audio"]))
            assert info.format == track["codec"].upper()
            assert info.samplerate == track["sample_rate"]
            assert info.channels == track["channels"]
            assert abs(info.frames / info.samplerate - track["duration"]) < 1e-3
            written, _ = read_audio(out / track["audio"])
            source, _ = read_audio(originals / track["audio"])
            assert np.array_equal(written, source)

    def test_the_reviewer_s_decisions_reach_the_release(self, tmp_path):
        quiet = session("SE0002", specs=DEFAULT_SEGMENTS[1:])
        originals = write_release(tmp_path / "originals", [session(), quiet])
        fills = write_fills(tmp_path, {"SE0001": kept(), "SE0002": kept()})
        state = tmp_path / "state"
        assert screen_release(originals, state, fills) == []
        masked = state_path(state, "SE0001")
        save_state(resolve(load_state(masked), MASKED, partner=PICKUP), masked)
        excluded = state_path(state, "SE0002")
        save_state(resolve(load_state(excluded), EXCLUDED), excluded)
        args, _ = build_arguments(tmp_path, originals, state, fills)

        assert run(*args) == 0

        assert files(tmp_path / OUT) == RELEASE
        assert [item["id"] for item in read_json(tmp_path / OUT / "manifest.json")["items"]] == [
            "SE0001"
        ]
        segments = read_json(tmp_path / OUT / "sessions/SE0001.json")["segments"]
        assert segments[0]["transcript"]["text"] == segments[0]["translation"]["text"] == MASK
        assert "| Sessions | 1 |" in (tmp_path / OUT / "README.md").read_text(encoding="utf-8")

    def test_a_crash_inside_a_gate_leaves_no_release_either(self, tmp_path, monkeypatch):
        def crash(*args, **kwargs):
            raise RuntimeError("a gate broke")

        args, _ = arguments(tmp_path)
        monkeypatch.setattr("release.build.gates.run", crash)

        with pytest.raises(RuntimeError, match="a gate broke"):
            run(*args)

        assert not (tmp_path / OUT).exists()
        assert leftovers(tmp_path) == []

    def test_the_build_opens_no_network_socket(self, tmp_path, monkeypatch):
        def refuse(*args, **kwargs):
            raise AssertionError("the build went to the network")

        args, _ = arguments(tmp_path)
        monkeypatch.setattr(socket, "socket", refuse)
        monkeypatch.setattr(socket, "getaddrinfo", refuse)

        assert run(*args) == 0

        assert files(tmp_path / OUT) == RELEASE


@pytest.mark.parametrize("gate", GATES)
def test_one_failing_fixture_per_gate_leaves_no_release(tmp_path, capsys, gate):
    args, excluded = arguments(tmp_path)
    BREAK[gate](args, excluded)

    assert run(*args) == 1

    out = tmp_path / OUT
    assert not out.exists()
    assert leftovers(tmp_path) == []
    lines = capsys.readouterr().err.splitlines()
    assert lines[-1] == summary(len(lines) - 1, out)
    assert lines[:-1], f"nothing reported for the {gate} gate"
    assert all(line.startswith(f"{gate}: ") for line in lines[:-1])
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "fills",
        "originals",
        "state",
        "withdrawn.txt",
    ]


class TestDestination:
    def test_a_destination_that_exists_is_left_alone(self, tmp_path, capsys):
        args, _ = arguments(tmp_path)
        out = tmp_path / OUT
        out.mkdir()
        (out / "kept.txt").write_text("earlier work", encoding="utf-8")

        assert run(*args) == 1

        assert [p.name for p in out.iterdir()] == ["kept.txt"]
        captured = capsys.readouterr()
        assert captured.err == (
            f"build: {out}: already exists; choose a fresh directory\n{summary(1, out)}\n"
        )
        assert captured.out == ""

    def test_a_missing_parent_directory_is_created(self, tmp_path):
        args, _ = arguments(tmp_path, out=f"deep/{OUT}")

        assert run(*args) == 0

        assert files(tmp_path / "deep" / OUT) == RELEASE
        assert leftovers(tmp_path / "deep") == []

    def test_a_destination_inside_the_originals_is_refused(self, tmp_path, capsys):
        args, _ = arguments(tmp_path, out=f"originals/{OUT}")

        assert run(*args) == 1

        out = tmp_path / "originals" / OUT
        assert not out.exists()
        assert leftovers(tmp_path) == []
        assert capsys.readouterr().err == (
            f"build: {out}: must be outside the originals and the review records\n"
            f"{summary(1, out)}\n"
        )


class TestCommandLine:
    def test_the_command_is_required(self):
        with pytest.raises(SystemExit) as caught:
            run()

        assert caught.value.code == 2

    def test_the_withdrawal_list_is_required(self):
        with pytest.raises(SystemExit) as caught:
            run("build", "originals", "--state", "state", "--out", "release")

        assert caught.value.code == 2

    def test_the_module_runs_from_the_command_line(self):
        result = subprocess.run(
            [sys.executable, "-m", "release", "--help"],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0
        assert "build" in result.stdout
