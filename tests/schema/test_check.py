"""The example passes; a speaker in two splits, and every other inconsistent record, is reported."""

import datetime
import errno
import os
import shutil

import pytest

from schema.check import check_manifests, main
from tests.schema.support import (
    EXAMPLE,
    TWO_SPLITS,
    changed,
    example,
    json_path,
    label,
    read,
    release,
    without,
    write,
)

MANIFEST = "manifest.json"
SESSION = "sessions/SE0001.json"
S0001 = "speakers/S0001.json"
S0002 = "speakers/S0002.json"
ITEM = ("items", 0)
SEGMENT = ("segments", 0)
ASSIGNED = "speaker S0001 is assigned to split "


def speaker_split(root, relative):
    return f"{label(root / relative)}: $.split"


TWO_SPLITS_PROBLEM = (
    f"{label(TWO_SPLITS / 'sessions/SE0002.json')}: $.speakers[0]: {ASSIGNED}"
    f"'dev' here and to split 'train' in {speaker_split(TWO_SPLITS, S0001)}"
)


def apply(root, changes):
    """Write each change in ``changes`` over the example, into ``root``.

    A change is a file under the release followed by one or more ``(path, value)`` pairs for it.
    """
    for relative, *mutations in changes:
        write(root, relative, changed(read(EXAMPLE / relative), *mutations))


def edit(root, relative, *mutations):
    """Write the record at ``relative`` under ``root`` with the ``(path, value)`` pairs in it."""
    write(root, relative, changed(read(root / relative), *mutations))


def places(root):
    return {"session": label(root / SESSION), "manifest": label(root / MANIFEST)}


REFERENCE = {"status": "reviewed", "by": "R0008"}


def in_test_split(root):
    """The example as a release in the test split, its texts fit to be references."""
    release(root)
    apply(
        root,
        [
            (S0001, (("split",), "test")),
            (S0002, (("split",), "test")),
            (
                SESSION,
                (("split",), "test"),
                (("speakers", 0, "split"), "test"),
                (("speakers", 1, "split"), "test"),
                ((*SEGMENT, "transcript", "provenance"), ["human:R0007"]),
                ((*SEGMENT, "transcript", "review"), REFERENCE),
                ((*SEGMENT, "translation", "review"), REFERENCE),
            ),
            (MANIFEST, ((*ITEM, "split"), "test")),
        ],
    )
    return root / MANIFEST


def another_test_session(root):
    """Add a second test session, SE0002, between two further speakers, to the release."""
    for before, after in (("S0001", "S0003"), ("S0002", "S0004")):
        shutil.copy(root / f"speakers/{before}.json", root / f"speakers/{after}.json")
        edit(
            root,
            f"speakers/{after}.json",
            (("code",), after),
            (("provenance",), [f"human:{after}"]),
        )
    shutil.copy(root / SESSION, root / "sessions/SE0002.json")
    edit(
        root,
        "sessions/SE0002.json",
        (("id",), "SE0002"),
        (("speakers", 0, "code"), "S0003"),
        (("speakers", 1, "code"), "S0004"),
        (("tracks", 0, "speaker"), "S0003"),
        (("tracks", 0, "provenance"), ["human:S0003"]),
        (("tracks", 0, "audio"), "audio/SE0002/T0001.flac"),
        (("tracks", 1, "speaker"), "S0004"),
        (("tracks", 1, "provenance"), ["human:S0004"]),
        (("tracks", 1, "audio"), "audio/SE0002/T0002.wav"),
        (("segments", 0, "speaker"), "S0003"),
        (("segments", 1, "speaker"), "S0004"),
        (("provenance",), ["human:S0003", "human:S0004"]),
    )
    item = read(root / MANIFEST)["items"][0]
    added = {
        **item,
        "id": "SE0002",
        "path": "sessions/SE0002.json",
        "provenance": ["human:S0003", "human:S0004"],
    }
    edit(root, MANIFEST, (("items",), [item, added]))


class TestExampleRelease:
    def test_it_passes(self):
        result = check_manifests([EXAMPLE / MANIFEST])

        assert result.problems == []
        assert (result.manifests, result.sessions, result.speakers) == (1, 1, 2)

    def test_the_command_exits_0(self, capsys):
        assert main([str(EXAMPLE)]) == 0
        assert (
            capsys.readouterr().out == "OK: 1 manifest, 1 session and 2 speaker records checked\n"
        )


class TestSpeakerInTwoSplits:
    def test_the_committed_fixture_is_reported(self):
        assert check_manifests([TWO_SPLITS / MANIFEST]).problems == [TWO_SPLITS_PROBLEM]

    def test_the_command_exits_1_and_names_the_problem(self, capsys):
        assert main([str(TWO_SPLITS)]) == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == f"{TWO_SPLITS_PROBLEM}\n1 problem found\n"

    def test_the_same_speaker_in_two_manifests_is_reported(self, tmp_path):
        first, second = tmp_path / "first", tmp_path / "second"
        release(first)
        release(second)
        apply(
            second,
            [
                (S0001, (("split",), "dev")),
                (SESSION, (("speakers", 0, "split"), "dev"), (("split",), "dev")),
                (MANIFEST, (("items", 0, "split"), "dev")),
            ],
        )

        problems = check_manifests([first / MANIFEST, second / MANIFEST]).problems

        assert problems == [
            f"{speaker_split(second, S0001)}: speaker S0001 is assigned to split 'dev' here and to "
            f"split 'train' in {speaker_split(first, S0001)}",
            f"{label(second / SESSION)}: $.speakers[0]: {ASSIGNED}'dev' here "
            f"and to split 'train' in {speaker_split(first, S0001)}",
            f"{label(second / SESSION)}: $.speakers: a 'dev' speaker and a 'train' speaker are in "
            "one session, so one of them would be published in two splits",
        ]

    def test_a_speaker_record_and_a_session_that_disagree_are_reported(self, tmp_path):
        root = tmp_path / "release"
        release(root)
        apply(root, [(S0002, (("split",), "dev"))])

        assert check_manifests([root / MANIFEST]).problems == [
            f"{label(root / SESSION)}: $.speakers[1]: speaker S0002 is assigned to split "
            f"'train' here and to split 'dev' in {speaker_split(root, S0002)}"
        ]


class TestReferences:
    """A text of a test session is a reference: a person wrote it and another checked it."""

    def test_a_test_release_written_and_checked_by_people_passes(self, tmp_path):
        result = check_manifests([in_test_split(tmp_path / "release")])

        assert result.problems == []
        assert (result.manifests, result.sessions, result.speakers) == (1, 1, 2)

    def test_the_rules_apply_to_test_sessions_only(self):
        assert check_manifests([EXAMPLE / MANIFEST]).problems == []

    def test_a_correction_by_the_second_reviewer_is_still_reviewed_by_another_person(
        self, tmp_path
    ):
        root = tmp_path / "release"
        in_test_split(root)
        edit(
            root,
            SESSION,
            (("segments", 1, "transcript", "provenance"), ["human:R0008", "human:R0009"]),
        )

        assert check_manifests([root / MANIFEST]).problems == []

    @pytest.mark.parametrize(
        ("change", "expected"),
        [
            pytest.param(
                (
                    ("segments", 1, "transcript", "provenance"),
                    ["model:parley-asr@0.1.0", "human:R0008"],
                ),
                "{session}: $.segments[1].transcript.provenance: a test text must be produced by "
                "people only, not by model:parley-asr@0.1.0",
                id="a-transcript-corrected-from-a-model-draft",
            ),
            pytest.param(
                (("segments", 0, "translation", "provenance"), ["model:parley-mt@0.1.0"]),
                "{session}: $.segments[0].translation.provenance: a test text must be produced by "
                "people only, not by model:parley-mt@0.1.0",
                id="a-translation-drafted-by-a-model",
            ),
            pytest.param(
                (("segments", 1, "translation", "review"), {"status": "unreviewed"}),
                "{session}: $.segments[1].translation.review.status: a test text must be reviewed "
                "before it is released",
                id="an-unreviewed-translation",
            ),
            pytest.param(
                (("segments", 1, "transcript", "review"), {"status": "reviewed", "by": "R0008"}),
                "{session}: $.segments[1].transcript.review.by: R0008 wrote this test text, so "
                "another person must review it",
                id="a-transcript-reviewed-by-its-author",
            ),
        ],
    )
    def test_it_is_reported_once(self, tmp_path, change, expected):
        root = tmp_path / "release"
        in_test_split(root)
        edit(root, SESSION, change)

        assert check_manifests([root / MANIFEST]).problems == [expected.format(**places(root))]

    def test_each_broken_rule_is_reported(self, tmp_path):
        root = tmp_path / "release"
        in_test_split(root)
        edit(
            root,
            SESSION,
            (
                ("segments", 0, "transcript", "provenance"),
                ["model:parley-asr@0.1.0", "human:R0007"],
            ),
            (("segments", 0, "transcript", "review"), {"status": "unreviewed"}),
        )

        assert check_manifests([root / MANIFEST]).problems == [
            f"{label(root / SESSION)}: $.segments[0].transcript.provenance: a test text must be "
            "produced by people only, not by model:parley-asr@0.1.0",
            f"{label(root / SESSION)}: $.segments[0].transcript.review.status: a test text must be "
            "reviewed before it is released",
        ]

    def test_a_text_without_provenance_is_reported_and_takes_no_further_part(self, tmp_path):
        root = tmp_path / "release"
        in_test_split(root)
        write(
            root,
            SESSION,
            without(read(root / SESSION), ("segments", 1, "translation"), "provenance"),
        )

        problems = check_manifests([root / MANIFEST]).problems

        assert len(problems) == 1
        assert problems[0].startswith(f"{label(root / SESSION)}: $.segments[1].translation: ")


class TestFrozenTestSet:
    """A release version names one test set. Under the same name and version it cannot change."""

    def two(self, tmp_path):
        first, second = tmp_path / "first", tmp_path / "second"
        in_test_split(first)
        in_test_split(second)
        return first, second

    def differs(self, changed_, first, change):
        return (
            f"{label(changed_ / MANIFEST)}: $.items: the test set differs from "
            f"{label(first / MANIFEST)}: {change}"
        )

    def test_the_same_test_set_under_the_same_name_and_version_passes(self, tmp_path):
        first, second = self.two(tmp_path)

        assert check_manifests([first / MANIFEST, second / MANIFEST]).problems == []

    @pytest.mark.parametrize(
        ("change", "expected"),
        [
            pytest.param(
                (("segments", 1, "translation", "text"), "ANOTHER-PLACEHOLDER"),
                "the translation of SE0001/SG0002 differs",
                id="a-test-translation-changed",
            ),
            pytest.param(
                (("segments", 0, "transcript", "text"), "ANOTHER-PLACEHOLDER"),
                "the transcript of SE0001/SG0001 differs",
                id="a-test-transcript-changed",
            ),
        ],
    )
    def test_a_changed_test_text_is_reported(self, tmp_path, change, expected):
        first, second = self.two(tmp_path)
        edit(second, SESSION, change)

        assert check_manifests([first / MANIFEST, second / MANIFEST]).problems == [
            self.differs(second, first, expected)
        ]

    def test_a_test_session_that_comes_or_goes_is_reported(self, tmp_path):
        first, second = self.two(tmp_path)
        another_test_session(second)

        assert check_manifests([first / MANIFEST, second / MANIFEST]).problems == [
            self.differs(second, first, "test session SE0002 is only in this release")
        ]
        assert check_manifests([second / MANIFEST, first / MANIFEST]).problems == [
            self.differs(first, second, "test session SE0002 is only in the other release")
        ]

    @pytest.mark.parametrize(
        ("change", "expected"),
        [
            pytest.param(
                lambda segments: segments[:1],
                "segment SE0001/SG0002 is only in the other release",
                id="a-segment-gone",
            ),
            pytest.param(
                lambda segments: [
                    *segments,
                    {**segments[1], "id": "SG0003", "start": 4.5, "end": 5.0},
                ],
                "segment SE0001/SG0003 is only in this release",
                id="a-segment-added",
            ),
        ],
    )
    def test_a_segment_that_comes_or_goes_is_reported(self, tmp_path, change, expected):
        first, second = self.two(tmp_path)
        edit(second, SESSION, (("segments",), change(read(second / SESSION)["segments"])))

        assert check_manifests([first / MANIFEST, second / MANIFEST]).problems == [
            self.differs(second, first, expected)
        ]

    def test_another_speaker_in_a_test_session_is_reported(self, tmp_path):
        first, second = self.two(tmp_path)
        shutil.copy(second / S0002, second / "speakers/S0003.json")
        (second / S0002).unlink()
        edit(
            second,
            "speakers/S0003.json",
            (("code",), "S0003"),
            (("provenance",), ["human:S0003"]),
        )
        edit(
            second,
            SESSION,
            (("speakers", 1, "code"), "S0003"),
            (("tracks", 1, "speaker"), "S0003"),
            (("tracks", 1, "provenance"), ["human:S0003"]),
            (("segments", 1, "speaker"), "S0003"),
            (("provenance",), ["human:S0001", "human:S0003"]),
        )
        edit(second, MANIFEST, ((*ITEM, "provenance"), ["human:S0001", "human:S0003"]))

        assert check_manifests([first / MANIFEST, second / MANIFEST]).problems == [
            self.differs(
                second,
                first,
                "test session SE0001 is between S0001 and S0003 here and between S0001 and S0002 "
                "in the other release",
            )
        ]

    def test_a_new_version_may_change_the_test_set(self, tmp_path):
        first, second = self.two(tmp_path)
        edit(second, MANIFEST, (("version",), "0.0.1"))
        edit(second, SESSION, (("segments", 1, "translation", "text"), "ANOTHER-PLACEHOLDER"))

        assert check_manifests([first / MANIFEST, second / MANIFEST]).problems == []

    def test_another_release_name_may_hold_another_test_set(self, tmp_path):
        first, second = self.two(tmp_path)
        edit(second, MANIFEST, (("name",), "parley-another-fixture"))
        edit(second, SESSION, (("segments", 1, "translation", "text"), "ANOTHER-PLACEHOLDER"))

        assert check_manifests([first / MANIFEST, second / MANIFEST]).problems == []

    def test_a_train_session_may_change_under_the_same_version(self, tmp_path):
        first, second = tmp_path / "first", tmp_path / "second"
        release(first)
        release(second)
        apply(second, [(SESSION, ((*SEGMENT, "transcript", "text"), "ANOTHER-PLACEHOLDER"))])

        assert check_manifests([first / MANIFEST, second / MANIFEST]).problems == []


class TestMixedPair:
    """A train speaker paired with a dev speaker would put one of them in both published splits."""

    MIXED = "a 'train' speaker and a 'dev' speaker are in one session"

    def mixed(self, root):
        """The two-split fixture, edited so that every declaration for S0001 says ``train``."""
        shutil.copytree(TWO_SPLITS, root)
        session = "sessions/SE0002.json"
        write(root, session, changed(read(root / session), (("speakers", 0, "split"), "train")))
        return root / MANIFEST

    def test_it_is_reported_within_one_manifest(self, tmp_path):
        root = tmp_path / "release"

        problems = check_manifests([self.mixed(root)]).problems

        assert len(problems) == 1
        assert problems[0].startswith(f"{label(root / 'sessions/SE0002.json')}: $.speakers: ")
        assert self.MIXED in problems[0]

    def test_it_is_reported_across_manifests(self, tmp_path):
        first, second = tmp_path / "first", tmp_path / "second"
        release(first)
        mixed = self.mixed(second)
        manifest = read(mixed)
        write(second, MANIFEST, {**manifest, "items": manifest["items"][1:]})

        problems = check_manifests([first / MANIFEST, mixed]).problems

        assert len(problems) == 1
        assert problems[0].startswith(f"{label(second / 'sessions/SE0002.json')}: $.speakers: ")
        assert self.MIXED in problems[0]

    def test_a_train_speaker_and_a_test_speaker_are_reported(self, tmp_path):
        root = tmp_path / "release"
        release(root)
        edit(root, S0002, (("split",), "test"))
        edit(root, SESSION, (("speakers", 1, "split"), "test"))

        problems = check_manifests([root / MANIFEST]).problems

        assert len(problems) == 1
        assert problems[0].startswith(f"{label(root / SESSION)}: $.speakers: ")
        assert "a 'train' speaker and a 'test' speaker are in one session" in problems[0]


class TestSpeakerRecord:
    def test_a_record_under_another_name_is_reported(self, tmp_path):
        root = tmp_path / "release"
        release(root)
        (root / S0001).rename(root / "speakers/other.json")

        assert check_manifests([root / MANIFEST]).problems == [
            f"{label(root / 'speakers/other.json')}: $.code: the record of speaker S0001 must be "
            "named S0001.json"
        ]

    @pytest.mark.parametrize("producer", ["model:parley-asr@0.1.0", "human:S0002", "human:R0007"])
    def test_a_record_not_produced_by_its_speaker_is_reported(self, tmp_path, producer):
        root = tmp_path / "release"
        release(root)
        apply(root, [(S0001, (("provenance",), [producer]))])

        assert check_manifests([root / MANIFEST]).problems == [
            f"{label(root / S0001)}: $.provenance: the record of S0001 must be produced by "
            "'human:S0001'"
        ]


class TestNonFiniteTimes:
    @pytest.mark.parametrize("number", [float("nan"), float("inf")])
    @pytest.mark.parametrize(
        "path",
        [("tracks", 0, "duration"), ("segments", 0, "start"), ("segments", 0, "end")],
        ids=["duration", "start", "end"],
    )
    def test_it_is_reported(self, tmp_path, path, number):
        root = tmp_path / "release"
        release(root)
        apply(root, [(SESSION, (path, number))])

        problems = check_manifests([root / MANIFEST]).problems

        where = f"{label(root / SESSION)}: {json_path(path)}: "
        assert f"{where}{number} is not a finite number" in problems


class TestOneInconsistency:
    @pytest.mark.parametrize(
        ("changes", "expected"),
        [
            pytest.param(
                [(S0002, (("split",), "dev")), (SESSION, (("speakers", 1, "split"), "dev"))],
                "{session}: $.speakers: a 'train' speaker and a 'dev' speaker are in one session, "
                "so one of them would be published in two splits",
                id="a-session-pairs-speakers-of-different-splits",
            ),
            pytest.param(
                [
                    (SESSION, (("split",), "dev")),
                    (MANIFEST, ((*ITEM, "split"), "dev")),
                ],
                "{session}: $.split: split 'dev' is not the speakers' 'train'",
                id="a-session-sits-in-another-split-than-its-speakers",
            ),
            pytest.param(
                [
                    (
                        SESSION,
                        (("tracks", 1, "audio"), "audio/SE0001//T0001.flac"),
                        (("tracks", 1, "codec"), "flac"),
                    )
                ],
                "{session}: $.tracks[1].audio: both tracks name the audio file "
                "'audio/SE0001/T0001.flac'",
                id="two-tracks-name-one-audio-file",
            ),
            pytest.param(
                [
                    (
                        SESSION,
                        (("speakers", 1, "code"), "S0001"),
                        (("tracks", 1, "speaker"), "S0001"),
                        (("segments", 1, "speaker"), "S0001"),
                        (("tracks", 1, "provenance"), ["human:S0001"]),
                        (("provenance",), ["human:S0001"]),
                    ),
                    (MANIFEST, (("items", 0, "provenance"), ["human:S0001"])),
                ],
                "{session}: $.speakers: the two speakers are not distinct",
                id="a-session-has-the-same-speaker-twice",
            ),
            pytest.param(
                [
                    (
                        SESSION,
                        (("tracks", 1, "speaker"), "S0001"),
                        (("tracks", 1, "provenance"), ["human:S0001"]),
                        (("segments", 1, "speaker"), "S0001"),
                    )
                ],
                "{session}: $.tracks: the tracks do not have one track per speaker",
                id="both-tracks-belong-to-one-speaker",
            ),
            pytest.param(
                [(SESSION, ((*SEGMENT, "speaker"), "S0002"))],
                "{session}: $.segments[0].speaker: 'S0002' is not the speaker on track T0001",
                id="a-segment-names-a-speaker-who-is-not-on-its-track",
            ),
            pytest.param(
                [(SESSION, ((*SEGMENT, "track"), "T0009"))],
                "{session}: $.segments[0].track: 'T0009' is not a track of this session",
                id="a-segment-names-a-track-the-session-does-not-have",
            ),
            pytest.param(
                [(SESSION, ((*SEGMENT, "start"), 2.0))],
                "{session}: $.segments[0]: end 2.0 does not come after start 2.0",
                id="a-segment-ends-before-it-starts",
            ),
            pytest.param(
                [(SESSION, ((*SEGMENT, "end"), 7.0))],
                "{session}: $.segments[0]: 7.0 is beyond the end of track T0001",
                id="a-segment-runs-past-the-end-of-its-track",
            ),
            pytest.param(
                [
                    (
                        SESSION,
                        (("segments", 1, "track"), "T0001"),
                        (("segments", 1, "speaker"), "S0001"),
                        (("segments", 1, "start"), 1.0),
                        (("segments", 1, "end"), 3.0),
                    )
                ],
                "{session}: $.segments[1]: overlaps segment SG0001 on track T0001",
                id="two-segments-of-one-track-overlap",
            ),
            pytest.param(
                [(SESSION, (("segments", 1, "id"), "SG0001"))],
                "{session}: $.segments[1].id: segment id 'SG0001' is used twice",
                id="a-segment-id-is-used-twice",
            ),
            pytest.param(
                [(SESSION, ((*SEGMENT, "translation", "language"), "en"))],
                "{session}: $.segments[0].translation.language: the translation is in 'en', "
                "the language of the segment",
                id="a-translation-is-in-the-language-of-its-segment",
            ),
            pytest.param(
                [
                    (SESSION, (("provenance",), ["human:S0001"])),
                    (MANIFEST, (("items", 0, "provenance"), ["human:S0001"])),
                ],
                "{session}: $.provenance: must name both speakers, S0001 and S0002, "
                "as its only producers",
                id="a-session-provenance-leaves-out-a-speaker",
            ),
            pytest.param(
                [
                    (SESSION, (("provenance",), ["human:S0001", "human:S0002", "human:R0007"])),
                    (
                        MANIFEST,
                        (("items", 0, "provenance"), ["human:S0001", "human:S0002", "human:R0007"]),
                    ),
                ],
                "{session}: $.provenance: must name both speakers, S0001 and S0002, "
                "as its only producers",
                id="a-session-provenance-names-someone-else",
            ),
            pytest.param(
                [(SESSION, (("tracks", 0, "provenance"), ["human:S0002"]))],
                "{session}: $.tracks[0].provenance: the track of S0001 must be produced "
                "by 'human:S0001'",
                id="a-track-provenance-names-another-speaker",
            ),
            pytest.param(
                [(MANIFEST, ((*ITEM, "split"), "dev"))],
                "{manifest}: $.items[0].split: 'dev' is not the split 'train' of session SE0001",
                id="a-manifest-item-names-another-split-than-its-session",
            ),
            pytest.param(
                [(MANIFEST, ((*ITEM, "id"), "SE0002"))],
                "{manifest}: $.items[0].id: 'SE0002' is not the id 'SE0001' of the session record",
                id="a-manifest-item-names-another-id-than-its-session",
            ),
            pytest.param(
                [(MANIFEST, ((*ITEM, "licence"), "CC0-1.0"))],
                "{manifest}: $.items[0].licence: 'CC0-1.0' is not the licence 'CC-BY-4.0' "
                "of session SE0001",
                id="a-manifest-item-names-another-licence-than-its-session",
            ),
            pytest.param(
                [(MANIFEST, ((*ITEM, "provenance"), ["human:S0001"]))],
                "{manifest}: $.items[0].provenance: ['human:S0001'] is not the provenance "
                "of session SE0001",
                id="a-manifest-item-has-another-provenance-than-its-session",
            ),
            pytest.param(
                [(MANIFEST, (("items",), [example(MANIFEST)["items"][0]] * 2))],
                "{manifest}: $.items[1].id: session SE0001 is listed twice",
                id="a-session-is-listed-twice",
            ),
            pytest.param(
                [(MANIFEST, ((*ITEM, "path"), "sessions/SE0009.json"))],
                "{manifest}: $.items[0].path: sessions/SE0009.json: not found",
                id="a-manifest-item-points-at-a-session-that-is-not-there",
            ),
        ],
    )
    def test_it_is_reported_once(self, tmp_path, changes, expected):
        root = tmp_path / "release"
        release(root)
        apply(root, changes)

        assert check_manifests([root / MANIFEST]).problems == [expected.format(**places(root))]

    def test_a_speaker_without_a_record_is_reported(self, tmp_path):
        root = tmp_path / "release"
        release(root)
        (root / S0002).unlink()

        assert check_manifests([root / MANIFEST]).problems == [
            f"{label(root / SESSION)}: $.speakers[1].code: speaker S0002 has no record in speakers/"
        ]


class TestBrokenFiles:
    def test_a_session_that_fails_its_schema_reports_only_that(self, tmp_path):
        root = tmp_path / "release"
        release(root)
        speakers = example(SESSION)["speakers"]
        apply(root, [(SESSION, (("speakers",), speakers + speakers[:1]))])

        problems = check_manifests([root / MANIFEST]).problems

        assert len(problems) == 1
        assert problems[0].startswith(f"{label(root / SESSION)}: $.speakers: ")

    def test_a_manifest_that_fails_its_schema_does_not_read_its_sessions(self, tmp_path):
        root = tmp_path / "release"
        manifest = release(root)
        item = example(MANIFEST)["items"][0]
        del item["licence"]
        write(root, MANIFEST, {**example(MANIFEST), "items": [item, {**item, "path": "nope.json"}]})

        assert check_manifests([manifest]).problems == [
            f"{label(manifest)}: $.items[0]: 'licence' is a required property",
            f"{label(manifest)}: $.items[1]: 'licence' is a required property",
        ]

    def test_a_file_that_is_not_json_is_reported(self, tmp_path):
        root = tmp_path / "release"
        release(root)
        (root / SESSION).write_text("{not json", encoding="utf-8")

        problems = check_manifests([root / MANIFEST]).problems

        assert len(problems) == 1
        assert problems[0].startswith(f"{label(root / SESSION)}: not valid JSON: ")

    def test_a_repeated_key_is_reported(self, tmp_path):
        root = tmp_path / "release"
        release(root)
        (root / SESSION).write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")

        problems = check_manifests([root / MANIFEST]).problems

        assert len(problems) == 1
        assert problems[0].startswith(f"{label(root / SESSION)}: not valid JSON: ")

    def test_a_speaker_record_that_fails_its_schema_is_reported_and_left_out(self, tmp_path):
        root = tmp_path / "release"
        release(root)
        write(root, S0002, changed(example(S0002), (("split",), "valid")))

        problems = check_manifests([root / MANIFEST]).problems

        assert len(problems) == 1
        assert problems[0].startswith(f"{label(root / S0002)}: $.split: ")


class TestCommand:
    def test_a_directory_without_a_manifest_exits_2(self, tmp_path, capsys):
        assert main([str(tmp_path)]) == 2
        assert capsys.readouterr().err == f"{tmp_path}: manifest.json not found\n"

    def test_one_record_is_checked_against_one_schema(self, capsys):
        path = EXAMPLE / SESSION

        assert main(["--kind", "session", str(path)]) == 0
        assert capsys.readouterr().out == f"OK: {path} is a valid session\n"

        assert main(["--kind", "speaker", str(path)]) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith(f"{label(path)}: ")
        assert captured.err.endswith("problems found\n")

    def test_an_empty_file_is_reported_once_and_checking_continues(self, tmp_path, capsys):
        empty, invalid = tmp_path / "empty.jsonl", tmp_path / "invalid.json"
        empty.touch()
        invalid.write_text("{", encoding="utf-8")

        assert main(["--kind", "session", str(empty), str(invalid)]) == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == (
            f"{label(empty)}: holds no record\n"
            f"{label(invalid)}: not valid JSON: Expecting property name enclosed in double "
            "quotes: line 1 column 2 (char 1)\n"
            "2 problems found\n"
        )

    def test_a_date_that_does_not_exist_is_reported_and_checking_continues(self, tmp_path, capsys):
        dated, invalid = tmp_path / "bad-date.yaml", tmp_path / "invalid.json"
        dated.write_text("date: 2026-02-30\n", encoding="utf-8")
        invalid.write_text("{", encoding="utf-8")
        with pytest.raises(ValueError) as no_such_day:  # the wording is the Python version's
            datetime.date(2026, 2, 30)

        assert main(["--kind", "session", str(dated), str(invalid)]) == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == (
            f"{label(dated)}: not valid YAML: {no_such_day.value}\n"
            f"{label(invalid)}: not valid JSON: Expecting property name enclosed in double "
            "quotes: line 1 column 2 (char 1)\n"
            "2 problems found\n"
        )

    def test_a_file_that_cannot_be_opened_is_named_once(self, tmp_path, capsys):
        missing, directory = tmp_path / "missing.json", tmp_path / "directory.json"
        directory.mkdir()

        assert main(["--kind", "session", str(missing), str(directory)]) == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == (
            f"{label(missing)}: cannot be read: {os.strerror(errno.ENOENT)}\n"
            f"{label(directory)}: cannot be read: {os.strerror(errno.EISDIR)}\n"
            "2 problems found\n"
        )

    def test_an_unknown_kind_is_a_usage_error(self):
        with pytest.raises(SystemExit) as raised:
            main(["--kind", "track", "x.json"])

        assert raised.value.code == 2
