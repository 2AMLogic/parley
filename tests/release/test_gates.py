"""Each gate fails on what it is for and says what it found, and lets a sound release through."""

from pathlib import Path

import pytest
import soundfile as sf

from release.__main__ import main
from release.gates import audio_problems, excluded_codes
from tests.release.support import (
    SESSION,
    arguments,
    flagged,
    leftovers,
    register_root,
    screen,
    withdrawn,
)
from tests.screening.support import (
    changed,
    read_audio,
    read_json,
    session,
    speaker,
    write_audio,
    write_json,
    write_release,
)
from tests.sources.support import ACCEPTED, PENDING, REJECTED, write

REJECTED_LINE = f"'{REJECTED}' is rejected in sources.yml: Non-commercial licence."
PENDING_LINE = f"'{PENDING}' is pending in sources.yml, not accepted: it needs an operator ruling"


def run(*argv):
    return main([str(arg) for arg in argv])


def staging_of(line):
    """The staging directory a schema problem's path starts at, from the line that names it."""
    return line[len("schema: ") : line.index("/release/")]


def failing(tmp_path, capsys, args):
    """Run a build that must fail; the lines it printed, without the summary."""
    out = Path(args[args.index("--out") + 1])

    assert run(*args) == 1

    assert not out.exists()
    assert leftovers(out.parent) == []
    lines = capsys.readouterr().err.splitlines()
    assert lines[-1].endswith(f"nothing is left at {out}")
    return lines[:-1]


class TestSchema:
    def test_a_speaker_in_two_splits_is_reported_as_the_dataset_check_words_it(
        self, tmp_path, capsys
    ):
        args, _ = arguments(tmp_path)
        path = args[1] / "speakers" / "S0002.json"
        write_json(path, read_json(path) | {"split": "dev"})

        lines = failing(tmp_path, capsys, args)

        staging = staging_of(lines[0])
        assert lines == [
            f"schema: {staging}/release/sessions/SE0001.json: $.speakers[1]: speaker S0002 is "
            f"assigned to split 'train' here and to split 'dev' in {staging}/release/speakers/"
            "S0002.json: $.split"
        ]

    def test_a_record_outside_its_schema_is_reported(self, tmp_path, capsys):
        args, _ = arguments(tmp_path)
        path = args[1] / "speakers" / "S0001.json"
        write_json(path, {k: v for k, v in read_json(path).items() if k != "first_language"})

        lines = failing(tmp_path, capsys, args)

        assert len(lines) == 1 and lines[0].startswith("schema: ")
        assert lines[0].endswith("speakers/S0001.json: $: 'first_language' is a required property")

    def test_a_test_text_that_a_model_drafted_fails_the_release(self, tmp_path, capsys):
        args, _ = arguments(tmp_path, test_split=True)
        path = args[1] / SESSION
        record = read_json(path)
        record["segments"][1]["transcript"]["provenance"] = ["model:parley-asr@0.1.0"]
        write_json(path, record)

        lines = failing(tmp_path, capsys, args)

        assert len(lines) == 1 and lines[0].startswith("schema: ")
        assert (
            "a test text must be produced by people only, not by model:parley-asr@0.1.0" in lines[0]
        )


class TestScreening:
    def test_an_unscreened_session_fails_the_release(self, tmp_path, capsys):
        args, _ = arguments(tmp_path)
        (args[3] / "SE0001.json").unlink()

        assert failing(tmp_path, capsys, args) == ["screening: SE0001: not screened"]

    def test_an_open_flag_fails_the_release(self, tmp_path, capsys):
        args, _ = flagged(tmp_path)

        assert failing(tmp_path, capsys, args) == [
            "screening: SE0001/SG0001/transcript#0: open flag (phone)",
            "screening: SE0001/SG0001/translation#0: open flag (phone)",
        ]

    def test_a_text_changed_since_screening_fails_the_release(self, tmp_path, capsys):
        args, _ = arguments(tmp_path)
        path = args[1] / SESSION
        record = read_json(path)
        record["segments"][0]["transcript"]["text"] = "Something else was said."
        write_json(path, record)

        lines = failing(tmp_path, capsys, args)

        assert lines == [
            "screening: SE0001/SG0001.transcript: changed since screening; screen it again"
        ]


class TestSources:
    def test_an_accepted_source_passes(self, tmp_path):
        args, _ = arguments(tmp_path, register=register_root(tmp_path / "repo"))
        args += ["--source", ACCEPTED]

        assert run(*args) == 0

    @pytest.mark.parametrize(
        ("ref", "why"),
        [
            (REJECTED, REJECTED_LINE),
            (PENDING, PENDING_LINE),
            ("fleurs", "'fleurs' is not listed in sources.yml"),
        ],
    )
    def test_a_source_the_register_does_not_accept_fails_the_release(
        self, tmp_path, capsys, ref, why
    ):
        args, _ = arguments(tmp_path, register=register_root(tmp_path / "repo"))
        args += ["--source", ref]

        assert failing(tmp_path, capsys, args) == [f"sources: --source {ref}: {why}"]

    def test_the_whole_repository_is_checked_as_the_licence_gate_does(self, tmp_path, capsys):
        repo = register_root(tmp_path / "repo")
        write(repo, "training/asr/en.yml", f"model: small\nsources: [{REJECTED}]\n")
        args, _ = arguments(tmp_path, register=repo)

        assert failing(tmp_path, capsys, args) == [
            f"sources: training/asr/en.yml: $.sources[0]: {REJECTED_LINE}"
        ]

    def test_a_register_that_cannot_be_read_fails_the_release(self, tmp_path, capsys):
        repo = register_root(tmp_path / "repo")
        (repo / "sources.yml").write_text("version: 1\nsources: []\n", encoding="utf-8")
        args, _ = arguments(tmp_path, register=repo)

        lines = failing(tmp_path, capsys, args)

        assert lines == [
            "sources: sources.yml: 'sources' must be a mapping from source id to record"
        ]

    def test_a_missing_register_fails_the_release(self, tmp_path, capsys):
        repo = register_root(tmp_path / "repo")
        (repo / "sources.yml").unlink()
        args, _ = arguments(tmp_path, register=repo)

        assert failing(tmp_path, capsys, args) == [
            f"sources: sources.yml: not found at {repo / 'sources.yml'}"
        ]


class TestWithdrawals:
    def test_an_empty_list_withdraws_nobody(self, tmp_path):
        args, excluded = arguments(tmp_path)
        excluded.write_text("\n\n", encoding="utf-8")

        assert run(*args) == 0

    def test_a_speaker_who_withdrew_fails_the_release_in_every_file_that_names_them(
        self, tmp_path, capsys
    ):
        args, excluded = arguments(tmp_path)
        excluded.write_text("S0002\n", encoding="utf-8")

        assert failing(tmp_path, capsys, args) == [
            "withdrawals: S0002: manifest.json",
            "withdrawals: S0002: sessions/SE0001.json",
            "withdrawals: S0002: speakers/S0002.json",
        ]

    def test_a_speaker_whose_sessions_were_all_left_out_is_still_caught_by_their_record(
        self, tmp_path, capsys
    ):
        args, excluded = arguments(tmp_path)
        write_json(args[1] / "speakers" / "S0009.json", speaker("S0009"))
        excluded.write_text("S0009\n", encoding="utf-8")

        assert failing(tmp_path, capsys, args) == ["withdrawals: S0009: speakers/S0009.json"]

    def test_a_code_that_is_not_in_the_release_passes(self, tmp_path):
        args, excluded = arguments(tmp_path)
        excluded.write_text("S0009\n", encoding="utf-8")

        assert run(*args) == 0

    def test_a_line_that_is_not_a_speaker_code_fails_the_release(self, tmp_path, capsys):
        args, excluded = arguments(tmp_path)
        excluded.write_text("S0009\n\nS01\n", encoding="utf-8")

        assert failing(tmp_path, capsys, args) == [
            f"withdrawals: {excluded}:3: 'S01' is not a speaker code"
        ]

    def test_a_missing_list_fails_the_release(self, tmp_path, capsys):
        args, excluded = arguments(tmp_path)
        excluded.unlink()

        assert failing(tmp_path, capsys, args) == [f"withdrawals: {excluded}: not found"]

    def test_a_directory_in_place_of_the_list_fails_the_release(self, tmp_path, capsys):
        args, excluded = arguments(tmp_path)
        excluded.unlink()
        excluded.mkdir()

        assert failing(tmp_path, capsys, args) == [f"withdrawals: {excluded}: is not a file"]


def test_excluded_codes_read_one_speaker_code_per_line(tmp_path):
    path = withdrawn(tmp_path, ("S0003", "S0003"))
    path.write_text(path.read_text(encoding="utf-8") + "  S0007  \n", encoding="utf-8")

    assert excluded_codes(path) == (["S0003", "S0003", "S0007"], [])


def test_excluded_codes_say_what_makes_a_line_unusable(tmp_path):
    path = tmp_path / "list.txt"
    path.write_bytes(b"S0003\n\xff\xfe\n")

    codes, problems = excluded_codes(path)

    assert (codes, len(problems)) == ([], 1)
    assert problems[0].startswith(f"{path}: cannot be read: ")


class TestAudio:
    def test_a_track_shorter_than_its_record_says_fails_the_release(self, tmp_path, capsys):
        args, _ = arguments(tmp_path)
        path = args[1] / "audio" / "SE0001" / "T0002.wav"
        data, rate = read_audio(path)
        write_audio(path, data[: 5 * rate], rate)

        assert failing(tmp_path, capsys, args) == [
            "audio: audio/SE0001/T0002.wav: lasts 5.000 s, but its track says 6.5 s"
        ]

    def test_a_track_at_another_sample_rate_fails_the_release(self, tmp_path, capsys):
        args, _ = arguments(tmp_path, rates={"T0002": 24000})

        assert failing(tmp_path, capsys, args) == [
            "audio: audio/SE0001/T0002.wav: 24000 samples per second, but its track says 48000"
        ]

    def test_a_track_whose_record_does_not_say_its_codec_fails_the_release_naming_every_problem(
        self, tmp_path, capsys
    ):
        args, _ = arguments(tmp_path)
        path = args[1] / SESSION
        record = read_json(path)
        del record["tracks"][0]["codec"]
        write_json(path, record)

        lines = failing(tmp_path, capsys, args)

        staging = staging_of(lines[0])
        assert lines == [
            f"schema: {staging}/release/sessions/SE0001.json: $.tracks[0]: 'codec' is a required "
            "property",
            "audio: audio/SE0001/T0001.flac: its track does not say codec",
        ]


def track_of(root, track="T0001"):
    return root / "audio" / "SE0001" / f"{track}.flac"


class TestAudioGate:
    def test_a_missing_track_is_reported(self, tmp_path):
        root = write_release(tmp_path / "release", [session()])
        track_of(root).unlink()

        assert audio_problems(root) == ["audio/SE0001/T0001.flac: not found"]

    def test_a_track_in_another_container_than_its_record_says_is_reported(self, tmp_path):
        root = write_release(tmp_path / "release", [session()])
        data, rate = read_audio(track_of(root))
        sf.write(str(track_of(root)), data, rate, format="WAV")

        assert audio_problems(root) == [
            "audio/SE0001/T0001.flac: holds WAV audio, but its track says flac"
        ]

    @pytest.mark.parametrize("field", ["codec", "channels"])
    def test_a_track_whose_record_does_not_say_its_codec_or_its_channels_is_reported(
        self, tmp_path, field
    ):
        root = write_release(tmp_path / "release", [session()])
        path = root / "sessions" / "SE0001.json"
        record = read_json(path)
        del record["tracks"][0][field]
        write_json(path, record)

        assert audio_problems(root) == [f"audio/SE0001/T0001.flac: its track does not say {field}"]

    @pytest.mark.parametrize("codec", [["flac"], {"name": "flac"}])
    def test_a_track_whose_codec_is_not_a_string_is_reported(self, tmp_path, codec):
        root = write_release(tmp_path / "release", [session()])
        path = root / "sessions" / "SE0001.json"
        write_json(path, changed(read_json(path), (("tracks", 0, "codec"), codec)))

        assert audio_problems(root) == ["audio/SE0001/T0001.flac: its track does not say codec"]

    def test_a_track_within_a_millisecond_of_its_record_passes_and_one_beyond_fails(self, tmp_path):
        root = write_release(tmp_path / "release", [session()])
        path = root / "sessions" / "SE0001.json"
        duration = ("tracks", 0, "duration")
        for claimed, expected in (
            (6.0009, []),
            (6.002, ["audio/SE0001/T0001.flac: lasts 6.000 s, but its track says 6.002 s"]),
        ):
            write_json(path, changed(read_json(path), (duration, claimed)))

            assert audio_problems(root) == expected


class TestEarlierReleases:
    def published(self, tmp_path, *, test_split=True):
        """Build the example, in the test split, into ``first``; the arguments of that build."""
        args, _ = arguments(tmp_path, out="first", test_split=test_split)
        assert run(*args) == 0
        return args

    def rebuild(self, args, out, *earlier):
        new = [*args]
        new[new.index("--out") + 1] = Path(args[args.index("--out") + 1]).parent / out
        for one in earlier:
            new += ["--earlier", one]
        return new

    def test_the_same_test_set_under_the_same_version_passes_with_an_earlier_release(
        self, tmp_path
    ):
        args = self.published(tmp_path)

        assert run(*self.rebuild(args, "second", tmp_path / "first")) == 0

    def test_an_earlier_release_may_be_given_by_its_manifest(self, tmp_path):
        args = self.published(tmp_path)

        assert run(*self.rebuild(args, "second", tmp_path / "first" / "manifest.json")) == 0

    def test_a_changed_test_text_under_the_same_version_fails_against_an_earlier_release(
        self, tmp_path, capsys
    ):
        args = self.published(tmp_path)
        path = args[1] / SESSION
        record = read_json(path)
        record["segments"][0]["transcript"]["text"] = "A corrected reference."
        write_json(path, record)
        screen(args[1], args[3], args[5])

        lines = failing(tmp_path, capsys, self.rebuild(args, "second", tmp_path / "first"))

        assert len(lines) == 1 and lines[0].startswith("schema: ")
        assert "the test set differs from" in lines[0]
        assert lines[0].endswith(": the transcript of SE0001/SG0001 differs")

    def test_without_an_earlier_release_a_changed_test_set_is_not_noticed(self, tmp_path):
        args = self.published(tmp_path)
        path = args[1] / SESSION
        record = read_json(path)
        record["segments"][0]["transcript"]["text"] = "A corrected reference."
        write_json(path, record)
        screen(args[1], args[3], args[5])

        assert run(*self.rebuild(args, "second")) == 0

    def test_a_speaker_in_another_split_than_an_earlier_release_fails(self, tmp_path, capsys):
        args = self.published(tmp_path)
        for path in (args[1] / "speakers").glob("*.json"):
            write_json(path, read_json(path) | {"split": "dev"})
        path = args[1] / SESSION
        write_json(
            path,
            changed(
                read_json(path),
                (("split",), "dev"),
                (("speakers", 0, "split"), "dev"),
                (("speakers", 1, "split"), "dev"),
            ),
        )
        path = args[1] / "manifest.json"
        write_json(path, changed(read_json(path), (("items", 0, "split"), "dev")))

        lines = failing(tmp_path, capsys, self.rebuild(args, "second", tmp_path / "first"))

        assert any(
            "speaker S0001 is assigned to split 'test' here and to split 'dev'" in line
            for line in lines
        )

    def test_an_earlier_release_that_is_not_there_fails_the_build(self, tmp_path, capsys):
        args = self.published(tmp_path)

        lines = failing(tmp_path, capsys, self.rebuild(args, "second", tmp_path / "nowhere"))

        assert lines == [
            f"schema: {tmp_path / 'nowhere' / 'manifest.json'}: "
            "cannot be read: No such file or directory"
        ]
