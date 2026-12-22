"""The gate passes a clean tree, and fails on any source the register does not accept."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sources.check import check_documents, check_file, find_data_files, main, source_problem
from sources.register import parse_register
from tests.sources.support import (
    ACCEPTED,
    PENDING,
    REJECTED,
    dump,
    register_data,
    write,
    write_register,
)

REPO = Path(__file__).resolve().parents[2]

UNLISTED = "'fleurs' is not listed in sources.yml"
REJECTED_LINE = f"'{REJECTED}' is rejected in sources.yml: Non-commercial licence."
PENDING_LINE = f"'{PENDING}' is pending in sources.yml, not accepted: it needs an operator ruling"
NOT_AN_ID = "must name a source id from sources.yml as text"


def run(root, *paths):
    return main(["--root", str(root), *(str(path) for path in paths)])


class TestCleanTree:
    def test_the_repository_passes_its_own_gate(self, capsys):
        assert main(["--root", str(REPO)]) == 0

        assert capsys.readouterr().out.startswith("OK: ")

    def test_a_config_naming_an_accepted_source_passes(self, tmp_path):
        write_register(tmp_path)
        write(tmp_path, "training/asr/en.yml", f"model: small\nsources: [{ACCEPTED}]\n")

        assert run(tmp_path) == 0

    def test_a_config_naming_no_source_passes(self, tmp_path):
        write_register(tmp_path)
        write(tmp_path, "training/mt/es-en.yaml", "model: small\n")

        assert run(tmp_path) == 0

    def test_the_success_message_says_how_many_files_were_checked(self, tmp_path, capsys):
        write_register(tmp_path)
        write(tmp_path, "training/asr/en.yml", "sources: []\n")

        assert run(tmp_path) == 0
        assert capsys.readouterr().out == "OK: 1 file checked against sources.yml\n"

        write(tmp_path, "datasets/release/manifest.json", "{}")

        assert run(tmp_path) == 0
        assert capsys.readouterr().out == "OK: 2 files checked against sources.yml\n"


@pytest.mark.parametrize(
    ("source", "wording"),
    [(REJECTED, REJECTED_LINE), (PENDING, PENDING_LINE)],
)
def test_a_source_that_is_not_accepted_fails(tmp_path, capsys, source, wording):
    write_register(tmp_path)
    write(tmp_path, "training/mt/config.yaml", f"sources:\n  - {ACCEPTED}\n  - {source}\n")

    assert run(tmp_path) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"training/mt/config.yaml: $.sources[1]: {wording}\n1 problem found\n"


def test_an_unlisted_source_fails(tmp_path, capsys):
    write_register(tmp_path)
    write(tmp_path, "datasets/release/manifest.json", json.dumps({"sources": ["fleurs"]}))

    assert run(tmp_path) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        captured.err
        == f"datasets/release/manifest.json: $.sources[0]: {UNLISTED}\n1 problem found\n"
    )


def test_a_single_source_key_is_read(tmp_path, capsys):
    write_register(tmp_path)
    write(tmp_path, "datasets/dev/manifest.yml", f"source: {REJECTED}\n")

    assert run(tmp_path) == 1
    assert (
        capsys.readouterr().err
        == f"datasets/dev/manifest.yml: $.source: {REJECTED_LINE}\n1 problem found\n"
    )


def test_sources_are_found_wherever_they_sit(tmp_path, capsys):
    write_register(tmp_path)
    items = [{"id": "s1", "source": ACCEPTED}, {"id": "s2", "source": "fleurs"}]
    write(tmp_path, "datasets/dev/manifest.json", json.dumps({"name": "dev", "items": items}))

    assert run(tmp_path) == 1
    assert capsys.readouterr().err == (
        f"datasets/dev/manifest.json: $.items[1].source: {UNLISTED}\n1 problem found\n"
    )


@pytest.mark.parametrize("suffix", ["jsonl", "ndjson"])
def test_a_json_lines_manifest_reports_the_line(tmp_path, capsys, suffix):
    write_register(tmp_path)
    lines = [{"id": 1}, {"source": ACCEPTED}, {"source": "fleurs"}]
    write(
        tmp_path,
        f"datasets/dev/manifest.{suffix}",
        "\n".join(json.dumps(line) for line in lines) + "\n",
    )

    assert run(tmp_path) == 1
    captured = capsys.readouterr()
    assert (
        captured.err
        == f"datasets/dev/manifest.{suffix}: line 3: $.source: {UNLISTED}\n1 problem found\n"
    )


@pytest.mark.parametrize("value", [123, {"name": "LibriSpeech"}, "", "  "])
def test_a_source_that_is_not_an_id_fails(tmp_path, capsys, value):
    write_register(tmp_path)
    write(tmp_path, "training/asr/en.yml", dump({"sources": [value]}))

    assert run(tmp_path) == 1

    err = capsys.readouterr().err
    assert err.startswith(f"training/asr/en.yml: $.sources[0]: {NOT_AN_ID}")
    assert f"{value!r}" in err


def test_every_problem_in_a_file_and_every_file_are_reported(tmp_path, capsys):
    write_register(tmp_path)
    write(tmp_path, "training/asr/en.yml", f"sources: [{REJECTED}, fleurs]\n")
    write(tmp_path, "training/mt/es-en.yml", f"sources: [{PENDING}]\n")

    assert run(tmp_path) == 1
    assert capsys.readouterr().err == (
        f"training/asr/en.yml: $.sources[0]: {REJECTED_LINE}\n"
        f"training/asr/en.yml: $.sources[1]: {UNLISTED}\n"
        f"training/mt/es-en.yml: $.sources[0]: {PENDING_LINE}\n"
        "3 problems found\n"
    )


class TestUnreadableFile:
    @pytest.mark.parametrize(
        ("name", "text", "start"),
        [
            ("training/asr/broken.yml", "sources: [unclosed", "not valid YAML"),
            ("training/asr/broken.yaml", "a: b\n  c: d\n", "not valid YAML"),
            ("training/asr/dated.yml", "date: 2026-02-30\n", "not valid YAML: "),
            ("training/asr/escape.yml", 'text: "\\UFFFFFFFF"\n', "not valid YAML: "),
            ("datasets/dev/manifest.json", '{"sources": [', "not valid JSON"),
            (
                "datasets/dev/manifest.json",
                '{"source": "a", "source": "b"}',
                "not valid JSON: duplicate key 'source'",
            ),
            (
                "datasets/dev/manifest.jsonl",
                '{"id": 1}\n{"source": }\n',
                "line 2 is not valid JSON",
            ),
        ],
    )
    def test_a_file_that_cannot_be_parsed_fails(self, tmp_path, capsys, name, text, start):
        write_register(tmp_path)
        write(tmp_path, name, text)

        assert run(tmp_path) == 1

        err = capsys.readouterr().err
        assert err.startswith(f"{name}: {start}")
        assert err.endswith("1 problem found\n")

    def test_a_repeated_key_fails_instead_of_keeping_the_last_value(self, tmp_path, capsys):
        write_register(tmp_path)
        write(tmp_path, "training/asr/en.yml", f"sources: [{ACCEPTED}]\nsources: [fleurs]\n")

        assert run(tmp_path) == 1
        assert capsys.readouterr().err.startswith(
            "training/asr/en.yml: not valid YAML: duplicate key 'sources'"
        )

    def test_a_file_that_cannot_be_decoded_fails(self, tmp_path, capsys):
        write_register(tmp_path)
        write(tmp_path, "training/en.yml", "sources: []\n")
        (tmp_path / "training" / "en.yml").write_bytes(b"\xff\xfe\x00sources")

        assert run(tmp_path) == 1
        assert capsys.readouterr().err.startswith("training/en.yml: cannot be read: ")


class TestOneId:
    @pytest.mark.parametrize(
        ("ref", "problem"),
        [
            (ACCEPTED, None),
            (f"  {ACCEPTED}\n", None),
            (PENDING, PENDING_LINE),
            (REJECTED, REJECTED_LINE),
            ("fleurs", UNLISTED),
            (3, f"{NOT_AN_ID}, not 3"),
            ("  ", f"{NOT_AN_ID}, not '  '"),
        ],
    )
    def test_why_one_id_is_refused_or_nothing_when_it_is_accepted(self, ref, problem):
        register = parse_register(register_data())

        assert source_problem(register, ref) == problem


class TestDocumentsAlreadyRead:
    def test_documents_a_caller_has_read_are_judged_with_the_places_the_reader_gives(self):
        register = parse_register(register_data())
        documents = [("", {"sources": [ACCEPTED, PENDING]}), ("line 2", {"source": REJECTED})]

        assert check_documents(documents, register, label="extra.jsonl") == [
            f"extra.jsonl: $.sources[1]: '{PENDING}' is pending in sources.yml, not accepted: "
            "it needs an operator ruling",
            f"extra.jsonl: line 2: $.source: {REJECTED_LINE}",
        ]

    def test_check_file_reports_what_the_same_check_finds_in_the_file_it_reads(self, tmp_path):
        write_register(tmp_path)
        name = "datasets/dev/manifest.jsonl"
        lines = [{"source": ACCEPTED}, {"source": REJECTED}]
        write(tmp_path, name, "\n".join(json.dumps(line) for line in lines) + "\n")
        register = parse_register(register_data())

        assert check_file(tmp_path / name, register, label=name) == [
            f"{name}: line 2: $.source: {REJECTED_LINE}"
        ]


class TestInvalidRegister:
    def test_an_invalid_register_fails_the_gate_before_any_file_is_read(self, tmp_path, capsys):
        write_register(tmp_path, text="version: 1\nsources: {}\n")
        write(tmp_path, "training/asr/en.yml", f"sources: [{ACCEPTED}]\n")

        assert run(tmp_path) == 1
        assert capsys.readouterr().err == (
            "sources.yml: 'sources' is empty: register at least one source\n1 problem found\n"
        )

    def test_a_missing_register_is_a_usage_error(self, tmp_path, capsys):
        nowhere = tmp_path / "nowhere"

        assert run(nowhere) == 2
        assert capsys.readouterr().err == f"sources.yml: not found in {nowhere}\n"


class TestWhatIsRead:
    def test_training_configs_and_manifests_are_found_in_name_order(self, tmp_path):
        write_register(tmp_path)
        for name in [
            "training/mt/b.yaml",
            "training/asr/a.json",
            "datasets/z/manifest.yml",
            "datasets/a/manifest.jsonl",
            "training/top.yml",
        ]:
            write(tmp_path, name, "sources: []\n")

        assert find_data_files(tmp_path) == [
            Path("datasets/a/manifest.jsonl"),
            Path("datasets/z/manifest.yml"),
            Path("training/top.yml"),
            Path("training/asr/a.json"),
            Path("training/mt/b.yaml"),
        ]

    @pytest.mark.parametrize(
        "name",
        [
            "tests/release/fixtures/manifest.yml",
            ".loom/sweep/manifest.json",
            "docs/.drafts/manifest.yml",
            "node_modules/pkg/manifest.json",
            "datasets/release/.staging/manifest.yml",
        ],
    )
    def test_hidden_test_and_dependency_directories_are_skipped(self, tmp_path, name):
        write_register(tmp_path)
        write(tmp_path, name, "sources: [fleurs]\n")

        assert run(tmp_path) == 0

    def test_only_yaml_and_json_under_training_and_named_manifests_are_read(self, tmp_path):
        write_register(tmp_path)
        write(tmp_path, "configs/train.yml", "sources: [fleurs]\n")
        write(tmp_path, "datasets/release/sessions.yml", "sources: [fleurs]\n")
        write(tmp_path, "datasets/release/manifests/session.json", "sources: [fleurs]\n")
        write(tmp_path, "training/asr/hparams.toml", 'sources = ["fleurs"]\n')

        assert run(tmp_path) == 0
        assert find_data_files(tmp_path) == []


class TestExplicitPaths:
    def test_extra_files_are_checked_whatever_their_name(self, tmp_path, capsys):
        write_register(tmp_path)
        write(tmp_path, "build/release/dataset/card.yml", "sources: [fleurs]\n")

        assert run(tmp_path, tmp_path / "build" / "release") == 1
        captured = capsys.readouterr()
        assert (
            captured.err
            == f"build/release/dataset/card.yml: $.sources[0]: {UNLISTED}\n1 problem found\n"
        )

    def test_a_file_outside_the_root_is_checked_under_its_own_path(self, tmp_path, capsys):
        repo = tmp_path / "repo"
        elsewhere = tmp_path / "elsewhere"
        write_register(repo)
        manifest = write(elsewhere, "manifest.yml", f"sources: [{REJECTED}]\n")

        assert run(repo, manifest) == 1
        captured = capsys.readouterr()
        assert captured.err == f"{manifest}: $.sources[0]: {REJECTED_LINE}\n1 problem found\n"

    def test_a_file_the_scan_already_covers_is_reported_once(self, tmp_path, capsys):
        write_register(tmp_path)
        write(tmp_path, "training/asr/en.yml", "sources: [fleurs]\n")

        assert run(tmp_path, tmp_path / "training") == 1
        captured = capsys.readouterr()
        assert captured.err == f"training/asr/en.yml: $.sources[0]: {UNLISTED}\n1 problem found\n"

    def test_a_named_file_that_is_not_yaml_or_json_fails(self, tmp_path, capsys):
        write_register(tmp_path)
        card = write(tmp_path, "build/release/card.toml", 'sources = ["fleurs"]\n')

        assert run(tmp_path, card) == 1
        captured = capsys.readouterr()
        expected = f"{card}: not a YAML or JSON file, so it cannot be read\n1 problem found\n"
        assert captured.err == expected

    def test_a_path_that_does_not_exist_fails(self, tmp_path, capsys):
        write_register(tmp_path)
        missing = tmp_path / "build" / "typo"

        assert run(tmp_path, missing) == 1
        assert capsys.readouterr().err == f"{missing}: not found\n1 problem found\n"


def test_the_module_runs_from_the_command_line(tmp_path):
    write_register(tmp_path)
    write(tmp_path, "training/asr/en.yml", "sources: [fleurs]\n")

    result = subprocess.run(
        [sys.executable, "-m", "sources.check", "--root", str(tmp_path)],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == f"training/asr/en.yml: $.sources[0]: {UNLISTED}\n1 problem found\n"
