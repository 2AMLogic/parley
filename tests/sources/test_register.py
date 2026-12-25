"""A well-formed register must load, and every malformed register must be reported precisely."""

import datetime as dt
import textwrap
from pathlib import Path

import pytest

from sources.register import RegisterError, load_register, parse_register
from tests.sources.support import PENDING, REJECTED, dump, record, write_register

REPO = Path(__file__).resolve().parents[2]
COMMITTED = REPO / "sources.yml"

QUOTES = {
    "multilingual-librispeech": ("CC-BY-4.0", "License: CC BY 4.0"),
    "librispeech": ("CC-BY-4.0", "License: CC BY 4.0"),
    "voxpopuli": ("CC0-1.0", "VoxPopuli Data | CC0"),
    "un-parallel-corpus": ("custom-terms", "must acknowledge the United Nations as the source"),
    "europarl": ("none-declared", "not aware of any copyright restrictions"),
    "wav2vec2-base-960h": ("Apache-2.0", "license: apache-2.0"),
    "wav2vec2-base": ("Apache-2.0", "license: apache-2.0"),
    "paracrawl": ("CC0-1.0", "the actual packaging of these parallel data"),
    "tatoeba-challenge-training-data": ("CC-BY-NC-SA-4.0", "CC-BY-NC-SA 4.0 license"),
    "whisper": ("MIT", "MIT License"),
    "nllb": ("CC-BY-NC-4.0", "CC-BY-NC 4.0"),
    "seamlessm4t": ("CC-BY-NC-4.0", "CC-BY-NC 4.0"),
}

# Proposed by issue #149 and not yet ruled on.
PROPOSALS = {
    "ami-manual-transcripts": ("CC-BY-4.0", "Creative Commons Attribution 4.0"),
    "taskmaster-1": ("CC-BY-4.0", "Attribution 4.0 License"),
    "massive": ("CC-BY-4.0", "SLURP text is licensed under CC BY 4.0"),
    "common-voice-sentence-collector": ("CC0-1.0", "released under a CC0"),
}

ID_RULE = "the source id must be lower-case letters and digits separated by single hyphens"
DATE_RULE = "'licence_read_on' must be a date written as 2026-12-22"
NEEDS_RULING = "an accepted source needs 'accepted_by' naming the operator ruling that accepted it"
NEVER_MODEL_OUTPUT = (
    "a model-output source can never be accepted: "
    "outside model output may not enter the data (CLAUDE.md rule 3)"
)


def one(**overrides):
    """A register holding one accepted source, ``x``, with ``overrides`` written over its record."""
    fields = {
        key: value
        for key, value in {**record("accepted"), **overrides}.items()
        if value is not None
    }
    return {"version": 1, "sources": {"x": fields}}


def problems(data):
    with pytest.raises(RegisterError) as raised:
        parse_register(data)
    return raised.value.errors


class TestWellFormedRegister:
    def test_every_source_loads_with_its_fields(self, tmp_path):
        sources = load_register(write_register(tmp_path)).sources

        assert list(sources) == ["librispeech", "paracrawl", "common-voice"]

        librispeech = sources["librispeech"]
        assert (librispeech.id, librispeech.name, librispeech.kind, librispeech.version) == (
            "librispeech",
            "LibriSpeech",
            "dataset",
            "SLR12",
        )
        assert librispeech.url == "https://example.org/librispeech"
        assert (librispeech.licence, librispeech.licence_statement) == (
            "CC-BY-4.0",
            "License: CC BY 4.0",
        )
        assert (librispeech.licence_url, librispeech.licence_read_on) == (
            "https://example.org/librispeech",
            "2026-12-22",
        )
        assert librispeech.status == "accepted"
        assert librispeech.accepted_by == "operator ruling, issue #1 comment"
        assert librispeech.rejected_reason is None
        assert librispeech.citation is None
        assert librispeech.notes is None

        assert sources[REJECTED].rejected_reason == "Non-commercial licence."
        assert sources[PENDING].accepted_by is None

    def test_an_unquoted_date_is_read_as_a_date_and_kept_as_iso_text(self, tmp_path):
        text = dump(one()).replace("licence_read_on: '2026-12-22'", "licence_read_on: 2026-12-22")
        loaded = load_register(write_register(tmp_path, text))

        assert loaded.get("x").licence_read_on == "2026-12-22"

    def test_notes_are_kept(self, tmp_path):
        data = one(notes="Read from the README.")
        loaded = load_register(write_register(tmp_path, dump(data)))

        assert loaded.get("x").notes == "Read from the README."

    def test_a_citation_is_kept(self, tmp_path):
        data = one(citation="Doe (2020), A Corpus, LREC 2020.")
        loaded = load_register(write_register(tmp_path, dump(data)))

        assert loaded.get("x").citation == "Doe (2020), A Corpus, LREC 2020."

    def test_get_answers_none_for_a_source_that_is_not_registered(self, tmp_path):
        assert load_register(write_register(tmp_path)).get("fleurs") is None

    def test_errors_are_listed_in_the_exception_message(self, tmp_path):
        with pytest.raises(RegisterError) as raised:
            load_register(write_register(tmp_path, text="version: 1\nsources: {}\n"))

        assert raised.value.errors == ["'sources' is empty: register at least one source"]
        assert str(raised.value) == "'sources' is empty: register at least one source"


class TestUnusableRegisterFile:
    def test_a_missing_register_is_an_error(self, tmp_path):
        path = tmp_path / "sources.yml"

        with pytest.raises(RegisterError) as raised:
            load_register(path)

        assert raised.value.errors == [f"not found at {path}"]

    def test_invalid_yaml_is_an_error(self, tmp_path):
        with pytest.raises(RegisterError) as raised:
            load_register(write_register(tmp_path, text="sources: [unclosed"))

        assert raised.value.errors[0].startswith("not valid YAML")

    def test_a_repeated_source_id_is_an_error(self, tmp_path):
        body = textwrap.indent(dump(record("accepted")), "    ")
        text = f"version: 1\nsources:\n  x:\n{body}  x:\n{body}"

        with pytest.raises(RegisterError) as raised:
            load_register(write_register(tmp_path, text))

        assert raised.value.errors[0].startswith("not valid YAML: duplicate key 'x'")

    @pytest.mark.parametrize(
        "text",
        ["", "---\n", "version: 1\nsources: {}\n---\nversion: 1\nsources: {}\n"],
    )
    def test_the_register_must_hold_exactly_one_document(self, tmp_path, text):
        with pytest.raises(RegisterError) as raised:
            load_register(write_register(tmp_path, text))

        assert raised.value.errors == ["it must hold exactly one YAML document"]


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ([], "the file must be a mapping with 'version' and 'sources'"),
        ({**one(), "source": {}}, "unknown top-level field 'source'"),
        ({**one(), "version": 2}, "'version' must be 1, not 2"),
        ({**one(), "version": True}, "'version' must be 1, not True"),
        ({**one(), "sources": []}, "'sources' must be a mapping from source id to record"),
        ({"version": 1, "sources": {}}, "'sources' is empty: register at least one source"),
        ({"version": 1, "sources": {"X Y": record("accepted")}}, f"sources.X Y: {ID_RULE}"),
        (
            {"version": 1, "sources": {"x": "LibriSpeech"}},
            "sources.x: the record must be a mapping of field names to values",
        ),
    ],
)
def test_a_malformed_structure_is_reported(data, expected):
    assert problems(data) == [expected]


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"url": None}, "sources.x: missing field 'url'"),
        ({"licence_statment": "License: CC BY 4.0"}, "sources.x: unknown field 'licence_statment'"),
        ({"version": 1.0}, "sources.x: 'version' must be text, not float"),
        ({"version": dt.date(2023, 9, 26)}, "sources.x: 'version' must be text, not date"),
        ({"name": "  "}, "sources.x: 'name' must not be blank"),
        ({"kind": "corpus"}, "sources.x: 'kind' must be one of dataset, model, model-output"),
        ({"status": "banned"}, "sources.x: 'status' must be one of accepted, rejected, pending"),
        ({"url": "openslr.org/12"}, "sources.x: 'url' must be an http or https address"),
        (
            {"licence_url": "ftp://example.org"},
            "sources.x: 'licence_url' must be an http or https address",
        ),
        ({"licence_read_on": "yesterday"}, f"sources.x: {DATE_RULE}"),
        ({"licence_read_on": 20261222}, f"sources.x: {DATE_RULE}"),
        ({"citation": 2005}, "sources.x: 'citation' must be text, not int"),
        ({"citation": " "}, "sources.x: 'citation' must not be blank"),
        ({"notes": 7}, "sources.x: 'notes' must be text, not int"),
    ],
)
def test_a_bad_field_is_reported(overrides, expected):
    assert problems(one(**overrides)) == [expected]


@pytest.mark.parametrize(
    ("status", "overrides", "expected"),
    [
        ("accepted", {"accepted_by": None}, f"sources.x: {NEEDS_RULING}"),
        (
            "pending",
            {"accepted_by": "someone"},
            "sources.x: 'accepted_by' belongs only on an accepted source",
        ),
        (
            "rejected",
            {"rejected_reason": None},
            "sources.x: a rejected source needs 'rejected_reason'",
        ),
        (
            "accepted",
            {"rejected_reason": "stale"},
            "sources.x: 'rejected_reason' belongs only on a rejected source",
        ),
        ("accepted", {"kind": "model-output"}, f"sources.x: {NEVER_MODEL_OUTPUT}"),
    ],
)
def test_a_status_rule_is_enforced(status, overrides, expected):
    data = {"version": 1, "sources": {"x": record(status, **overrides)}}

    assert problems(data) == [expected]


def test_every_problem_is_reported_at_once():
    data = {
        "version": 2,
        "source": {},
        "sources": {"x": record("accepted", url=None), "y!": record("pending")},
    }

    assert problems(data) == [
        "unknown top-level field 'source'",
        "'version' must be 1, not 2",
        "sources.x: missing field 'url'",
        f"sources.y!: {ID_RULE}",
    ]


class TestCommittedRegister:
    def test_it_validates(self):
        load_register(COMMITTED)

    def test_the_sources_already_ruled_on_are_seeded_with_their_quote_and_date(self):
        sources = load_register(COMMITTED).sources

        assert set(sources) == set(QUOTES) | set(PROPOSALS)
        for source_id, (licence, quote) in QUOTES.items():
            source = sources[source_id]
            assert source.licence == licence, source_id
            assert quote in source.licence_statement, source_id
            assert source.licence_read_on == "2026-12-22", source_id
            assert source.licence_url.startswith("https://"), source_id

    def test_the_proposed_sources_are_pending_with_their_quote_and_date(self):
        sources = load_register(COMMITTED).sources

        for source_id, (licence, quote) in PROPOSALS.items():
            source = sources[source_id]
            assert source.status == "pending", source_id
            assert source.licence == licence, source_id
            assert quote in source.licence_statement, source_id
            assert source.licence_read_on == "2026-12-25", source_id
            assert source.licence_url.startswith("https://"), source_id

    def test_the_accepted_and_rejected_seeds_are_the_ones_ruled_on(self):
        sources = load_register(COMMITTED).sources

        assert {s.id for s in sources.values() if s.status == "accepted"} == {
            "multilingual-librispeech",
            "librispeech",
            "voxpopuli",
            "un-parallel-corpus",
            "europarl",
            "wav2vec2-base-960h",
            "wav2vec2-base",
        }
        assert {s.id for s in sources.values() if s.status == "rejected"} == {
            "paracrawl",
            "tatoeba-challenge-training-data",
            "whisper",
            "nllb",
            "seamlessm4t",
        }
        assert {s.id for s in sources.values() if s.status == "pending"} == set(PROPOSALS)

    def test_the_starting_weights_are_models_with_operator_rulings(self):
        sources = load_register(COMMITTED).sources

        for source_id in ("wav2vec2-base-960h", "wav2vec2-base"):
            assert sources[source_id].kind == "model", source_id
            assert "facebook/" in sources[source_id].url, source_id
            assert "issue #8" in sources[source_id].accepted_by
        assert "2026-12-22" in sources["wav2vec2-base"].accepted_by
        assert "Spanish" in sources["wav2vec2-base"].notes

    def test_the_two_operator_rulings_of_2026_12_21_are_recorded(self):
        sources = load_register(COMMITTED).sources

        for source_id in ("un-parallel-corpus", "europarl"):
            assert "2026-12-21" in sources[source_id].accepted_by, source_id
        assert "United Nations" in sources["un-parallel-corpus"].accepted_by
        assert sources["un-parallel-corpus"].version == "1.0"

    def test_the_citations_the_sources_ask_for_are_recorded_once(self):
        sources = load_register(COMMITTED).sources

        assert {
            s.id: s.citation
            for s in sources.values()
            if s.citation is not None and s.id not in PROPOSALS
        } == {
            "un-parallel-corpus": (
                "Ziemski, Junczys-Dowmunt and Pouliquen (2016), "
                "The United Nations Parallel Corpus, LREC'16."
            ),
            "europarl": (
                "Koehn (2005), Europarl: A Parallel Corpus for Statistical Machine Translation, "
                "MT Summit 2005."
            ),
        }
        assert "Ziemski" not in sources["un-parallel-corpus"].notes
        assert "Koehn" not in sources["europarl"].notes

    def test_outside_model_outputs_are_registered_as_rejected_model_output(self):
        sources = load_register(COMMITTED).sources

        for source_id in ("whisper", "nllb", "seamlessm4t"):
            assert sources[source_id].kind == "model-output", source_id
            assert "rule 3" in sources[source_id].rejected_reason, source_id
