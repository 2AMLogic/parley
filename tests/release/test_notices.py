"""The card, the licence file and the attribution file are written from what the release holds."""

from pathlib import Path

import yaml

from release.__main__ import main
from release.notices import ATTRIBUTION, CARD, LICENCE, UN_ACKNOWLEDGEMENT, dataset_card
from sources.register import load_register
from tests.release.support import OUT, REPO, arguments, register_root
from tests.screening.support import changed, read_json, session, speaker, write_json, write_release
from tests.sources.support import ACCEPTED

UN = "un-parallel-corpus"
EUROPARL = "europarl"


def run(*argv):
    return main([str(arg) for arg in argv])


def built(tmp_path, *sources, register=None):
    """Build the screened example with ``sources`` named for it; return the release directory."""
    args, _ = arguments(tmp_path, register=register)
    args += [part for ref in sources for part in ("--source", ref)]
    assert run(*args) == 0
    return tmp_path / OUT


def text(root, name):
    return (Path(root) / name).read_text(encoding="utf-8")


def between(record, codes, split):
    """``record`` as a conversation between ``codes``, both in ``split``."""
    who = {"T0001": codes[0], "T0002": codes[1]}
    record["split"] = split
    record["speakers"] = [{"code": code, "split": split} for code in codes]
    record["provenance"] = [f"human:{code}" for code in codes]
    for track in record["tracks"]:
        track["speaker"] = who[track["id"]]
        track["provenance"] = [f"human:{track['speaker']}"]
    for segment in record["segments"]:
        segment["speaker"] = who[segment["track"]]
    return record


def two_splits(root):
    """A release of two sessions in two splits, between four speakers, on generated audio."""
    root = write_release(
        root,
        [session(), between(session("SE0002"), ("S0003", "S0004"), "dev")],
        codes=("S0001", "S0002", "S0003", "S0004"),
    )
    for code in ("S0003", "S0004"):
        write_json(root / "speakers" / f"{code}.json", speaker(code, "dev"))
    return root


class TestCard:
    def test_the_front_matter_is_yaml_and_names_the_licence_and_the_languages(self, tmp_path):
        card = text(built(tmp_path), CARD)

        assert yaml.safe_load(card[4 : card.index("\n---\n")]) == {
            "license": "cc-by-4.0",
            "language": ["en", "es"],
            "pretty_name": "Parley Validation Fixture",
            "task_categories": ["automatic-speech-recognition", "translation"],
            "tags": ["speech", "conversation", "english", "spanish"],
        }

    def test_the_summary_is_counted_from_the_records(self, tmp_path):
        card = text(built(tmp_path), CARD)

        for line in (
            "# Parley Validation Fixture, version 0.0.0",
            "| Release | `parley-validation-fixture`, version `0.0.0` |",
            "| Date | 2026-12-22 |",
            f"| Licence | CC-BY-4.0; the licence text is in `{LICENCE}` |",
            "| Languages | en, es |",
            "| Sessions | 1 |",
            "| Speakers | 2 |",
            "| Segments | 2 |",
            "| Audio | 12.5 seconds |",
            "| train | 1 | 2 | 12.5 seconds |",
            "and a translation.",
            "This release holds 1 session between 2 speakers, 2 segments and 12.5 seconds of "
            "audio.",
            f"every source it draws on, are in `{ATTRIBUTION}`.",
        ):
            assert line in card
        assert "| dev |" not in card and "| test |" not in card

    def test_every_split_is_counted_on_its_own(self, tmp_path):
        card = dataset_card(
            two_splits(tmp_path / "release"), read_json(tmp_path / "release/manifest.json")
        )

        assert "| train | 1 | 2 | 12.5 seconds |" in card
        assert "| dev | 1 | 2 | 12.5 seconds |" in card
        assert (
            "This release holds 2 sessions between 4 speakers, 6 segments and 25.0 seconds of "
            "audio."
        ) in card
        assert "| Sessions | 2 |" in card and "| Speakers | 4 |" in card

    def test_long_audio_is_written_in_hours(self, tmp_path):
        root = two_splits(tmp_path / "release")
        path = root / "sessions" / "SE0001.json"
        write_json(path, changed(read_json(path), (("tracks", 0, "duration"), 3700.0)))
        card = dataset_card(root, read_json(root / "manifest.json"))

        assert "| train | 1 | 2 | 1.0 hours |" in card
        assert "| dev | 1 | 2 | 12.5 seconds |" in card
        assert "| Audio | 1.0 hours |" in card

    def test_a_record_outside_its_schema_is_not_counted(self, tmp_path):
        root = two_splits(tmp_path / "release")
        path = root / "speakers" / "S0004.json"
        write_json(path, {k: v for k, v in read_json(path).items() if k != "region"})
        card = dataset_card(root, read_json(root / "manifest.json"))

        assert "| Speakers | 3 |" in card
        assert "| dev | 1 | 1 | 12.5 seconds |" in card


class TestLicence:
    def test_the_licence_file_is_the_repository_s_text_for_the_release_s_licence(self, tmp_path):
        assert (built(tmp_path) / LICENCE).read_bytes() == (
            REPO / "LICENSES" / "CC-BY-4.0.txt"
        ).read_bytes()

    def test_a_licence_whose_text_the_repository_does_not_keep_stops_the_build(
        self, tmp_path, capsys
    ):
        args, _ = arguments(tmp_path)
        path = args[1] / "manifest.json"
        write_json(path, changed(read_json(path), (("licence",), "MIT")))

        assert run(*args) == 1

        out = tmp_path / OUT
        assert not out.exists() and not (out.parent / LICENCE).exists()
        assert capsys.readouterr().err == (
            f"build: MIT: the text of this licence is not kept in the repository at {REPO}, so "
            f"{LICENCE} cannot be written\n1 problem found; nothing is left at {out}\n"
        )


class TestAttribution:
    def test_no_source_is_named_when_none_is_given(self, tmp_path):
        attribution = text(built(tmp_path), ATTRIBUTION)

        assert "No external source is named for this release." in attribution
        assert "Licence statement" not in attribution

    def test_the_credit_line_names_the_release_and_its_publisher(self, tmp_path):
        attribution = text(built(tmp_path), ATTRIBUTION)

        assert (
            "> Two AM Logic, Inc. (2026). Parley Validation Fixture, version 0.0.0. "
            "https://github.com/2AMLogic/parley"
        ) in attribution

    def test_a_source_named_twice_is_written_once_in_its_own_words(self, tmp_path):
        attribution = text(
            built(tmp_path, ACCEPTED, ACCEPTED, register=register_root(tmp_path / "repo")),
            ATTRIBUTION,
        )
        librispeech = load_register(tmp_path / "repo" / "sources.yml").get(ACCEPTED)

        assert attribution.count("\n- **") == 1
        assert (
            f"- **{librispeech.name}**, version {librispeech.version}. Licence: "
            f"{librispeech.licence}. <{librispeech.url}>"
        ) in attribution
        assert (
            f"  - Licence statement, read on {librispeech.licence_read_on} at "
            f'<{librispeech.licence_url}>: "{librispeech.licence_statement}"'
        ) in attribution
        assert "Citation:" not in attribution and "Notes:" not in attribution
        assert "United Nations" not in attribution

    def test_the_united_nations_is_credited_when_its_corpus_is_named(self, tmp_path):
        attribution = text(built(tmp_path, EUROPARL, UN), ATTRIBUTION)
        register = load_register(REPO / "sources.yml")
        united_nations, europarl = register.get(UN), register.get(EUROPARL)

        assert (
            f"- **{united_nations.name}**, version {united_nations.version}. Licence: "
            f"{united_nations.licence}. <{united_nations.url}>\n"
            f"  - {UN_ACKNOWLEDGEMENT}\n"
            f"  - Licence statement, read on {united_nations.licence_read_on} at "
            f'<{united_nations.licence_url}>: "{united_nations.licence_statement}"\n'
            f"  - Citation: {united_nations.citation}\n"
            f"  - Notes: {united_nations.notes}"
        ) in attribution
        assert (
            f"- **{europarl.name}**, version {europarl.version}. Licence: {europarl.licence}. "
            f"<{europarl.url}>\n"
            f"  - Licence statement, read on {europarl.licence_read_on} at "
            f'<{europarl.licence_url}>: "{europarl.licence_statement}"\n'
            f"  - Citation: {europarl.citation}"
        ) in attribution
        assert attribution.count(UN_ACKNOWLEDGEMENT) == 1
