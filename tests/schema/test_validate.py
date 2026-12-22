"""Sound schemas, a validating example, and refusal of records without licence or provenance."""

import pytest
from jsonschema import Draft202012Validator

from schema.check import KINDS, load_schema, validate
from tests.schema.support import TWO_SPLITS, changed, example, json_path, read, without

MANIFEST = "manifest.json"
RECORDS = {
    "session": "sessions/SE0001.json",
    "speaker": "speakers/S0001.json",
    "manifest": MANIFEST,
}
REQUIRED = "is a required property"

MISSING = [
    ("session", (), "licence"),
    ("session", (), "provenance"),
    ("session", ("tracks", 0), "provenance"),
    ("session", ("segments", 0, "transcript"), "provenance"),
    ("session", ("segments", 0, "translation"), "provenance"),
    ("session", ("segments", 0, "translation"), "review"),
    ("speaker", (), "licence"),
    ("speaker", (), "provenance"),
    ("manifest", (), "licence"),
    ("manifest", ("items", 0), "licence"),
    ("manifest", ("items", 0), "provenance"),
]

SEGMENT = ("segments", 0)
SPEAKERS = example("sessions/SE0001.json")["speakers"]
TRACKS = example("sessions/SE0001.json")["tracks"]
REJECTED = [
    (
        "a speaker record carries a name",
        "speaker",
        (),
        "name",
        "Ana",
        "Additional properties are not",
    ),
    ("a speaker code has another shape", "speaker", (), "code", "S1", "does not match"),
    ("a split is not one of the three", "speaker", (), "split", "valid", "is not one of"),
    ("an age band is not on the list", "speaker", (), "age_band", "25 to 34", "is not one of"),
    (
        "a session carries a field of its own",
        "session",
        (),
        "notes",
        "x",
        "Additional properties are not",
    ),
    ("a session date is not a date", "session", (), "date", "01/02/2026", "is not a 'date'"),
    ("a session date is not a real day", "session", (), "date", "2026-02-30", "is not a 'date'"),
    ("a session has one track", "session", (), "tracks", TRACKS[:1], "is too short"),
    ("a session has one speaker", "session", (), "speakers", SPEAKERS[:1], "is too short"),
    (
        "a session has three speakers",
        "session",
        (),
        "speakers",
        SPEAKERS + SPEAKERS[:1],
        "is too long",
    ),
    ("the audio uses a lossy codec", "session", ("tracks", 0), "codec", "mp3", "is not one of"),
    (
        "the audio is below 16 kHz",
        "session",
        ("tracks", 0),
        "sample_rate",
        8000,
        "less than the minimum",
    ),
    ("the audio is stereo", "session", ("tracks", 0), "channels", 2, "1 was expected"),
    (
        "the audio path is absolute",
        "session",
        ("tracks", 0),
        "audio",
        "/data/T0001.flac",
        "does not match",
    ),
    (
        "the audio path leaves the release",
        "session",
        ("tracks", 0),
        "audio",
        "audio/../T0001.flac",
        "should not be valid",
    ),
    (
        "a reviewed transcript names no reviewer",
        "session",
        (*SEGMENT, "transcript"),
        "review",
        {"status": "reviewed"},
        REQUIRED,
    ),
    (
        "a reviewed translation names no reviewer",
        "session",
        (*SEGMENT, "translation"),
        "review",
        {"status": "reviewed"},
        REQUIRED,
    ),
    (
        "an unreviewed text names a reviewer",
        "session",
        (*SEGMENT, "translation"),
        "review",
        {"status": "unreviewed", "by": "R0007"},
        "should not be valid",
    ),
    (
        "a reviewer code has another shape",
        "session",
        (*SEGMENT, "transcript"),
        "review",
        {"status": "reviewed", "by": "R7"},
        "does not match",
    ),
    (
        "a text is attributed to an outside model",
        "session",
        (*SEGMENT, "transcript"),
        "provenance",
        ["model:whisper@1.0.0"],
        "does not match",
    ),
    (
        "a model version is missing",
        "session",
        (*SEGMENT, "transcript"),
        "provenance",
        ["model:parley-asr"],
        "does not match",
    ),
    ("a segment is in an unknown language", "session", SEGMENT, "language", "fr", "is not one of"),
    (
        "a session licence is not accepted",
        "session",
        (),
        "licence",
        "CC-BY-NC-4.0",
        "is not one of",
    ),
    (
        "a speaker record licence is not accepted",
        "speaker",
        (),
        "licence",
        "CC-BY-SA-4.0",
        "is not one of",
    ),
    ("a manifest licence is not accepted", "manifest", (), "licence", "custom", "is not one of"),
    (
        "an item licence is not accepted",
        "manifest",
        ("items", 0),
        "licence",
        "CC-BY-NC-4.0",
        "is not one of",
    ),
    ("a session id has another shape", "manifest", ("items", 0), "id", "SE1", "does not match"),
]

# jsonschema words the refusal of an empty value differently from one release to the next:
# "is too short" before 4.21, "should be non-empty" from it. These rows name the field alone.
EMPTY = [
    ("a session has no segment", "session", (), "segments", []),
    ("a text has no producer", "session", (*SEGMENT, "translation"), "provenance", []),
    ("a text is empty", "session", (*SEGMENT, "translation"), "text", ""),
    ("a manifest lists no session", "manifest", (), "items", []),
]


@pytest.mark.parametrize("kind", KINDS)
def test_each_schema_is_valid_draft_2020_12(kind):
    Draft202012Validator.check_schema(load_schema(kind))


@pytest.mark.parametrize(("kind", "relative"), sorted(RECORDS.items()))
def test_the_example_validates(kind, relative):
    assert validate(example(relative), kind) == []


def test_both_speaker_records_of_the_example_validate():
    assert validate(example("speakers/S0002.json"), "speaker") == []


def kind_of(path):
    if path.name == MANIFEST:
        return "manifest"
    return "speaker" if path.parent.name == "speakers" else "session"


@pytest.mark.parametrize(
    "path", sorted(TWO_SPLITS.rglob("*.json")), ids=lambda path: str(path.relative_to(TWO_SPLITS))
)
def test_each_record_of_the_failing_fixture_is_valid_on_its_own(path):
    assert validate(read(path), kind_of(path)) == []


@pytest.mark.parametrize(("kind", "path", "field"), MISSING, ids=lambda value: str(value))
def test_a_missing_licence_or_provenance_is_rejected(kind, path, field):
    document = without(example(RECORDS[kind]), path, field)

    assert validate(document, kind) == [f"{json_path(path)}: '{field}' {REQUIRED}"]


@pytest.mark.parametrize(
    ("kind", "path", "field", "value", "message"),
    [
        pytest.param(kind, path, field, value, message, id=name)
        for name, kind, path, field, value, message in REJECTED
    ],
)
def test_a_record_that_breaks_a_rule_is_rejected(kind, path, field, value, message):
    document = changed(example(RECORDS[kind]), ((*path, field), value))

    errors = validate(document, kind)

    assert len(errors) == 1
    location, _, detail = errors[0].partition(": ")
    assert location.startswith(json_path(path))
    assert message in detail


@pytest.mark.parametrize(
    ("kind", "path", "field", "value"),
    [pytest.param(kind, path, field, value, id=name) for name, kind, path, field, value in EMPTY],
)
def test_an_empty_value_is_rejected_at_its_field(kind, path, field, value):
    document = changed(example(RECORDS[kind]), ((*path, field), value))

    errors = validate(document, kind)

    assert len(errors) == 1
    assert errors[0].startswith(f"{json_path((*path, field))}: ")
