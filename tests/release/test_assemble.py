"""Assembling the private originals of a release from what the export Worker serves.

Every track is generated and every record is invented: nothing here is a recording. The
end-to-end test drives the site's own storage, import and review code through
``site/test/assemble-fixture.js``.
"""

import copy
import datetime as dt
import http.server
import io
import json
import math
import os
import re
import shutil
import subprocess
import threading
import urllib.parse
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from release import assemble, export
from release.__main__ import main
from schema.check import check_manifests
from screening.screen import screen_release
from tests.schema.support import REPO
from tests.screening.support import kept, speaker

SITE = REPO / "site"
RATE = 16000
STAMP = 1797984000  # a completion time, in seconds
ZERO = int(dt.datetime(2026, 12, 23, 12, tzinfo=dt.timezone.utc).timestamp() * 1000)
DAY = "2026-12-23"
TOKEN = "synthetic-export-token"
ORIGIN = "https://export.example.test"
OFFSETS = {"T0001": 0.0, "T0002": 0.4}
CODES = ("S0001", "S0002")
TRACKS = [
    {
        "id": "T0001",
        "speaker": "S0001",
        "language": "en",
        "offset": 0.0,
        "device_class": "laptop",
        "room_noise": "quiet",
    },
    {
        "id": "T0002",
        "speaker": "S0002",
        "language": "es",
        "offset": 0.4,
        "device_class": "phone",
        "room_noise": "moderate",
    },
]
FILES = [
    "audio/SE0001/T0001.flac",
    "audio/SE0001/T0002.flac",
    "manifest.json",
    "sessions/SE0001.json",
    "speakers/S0001.json",
    "speakers/S0002.json",
]


def text(review="reviewed"):
    """A text as the review workspace stores it."""
    status = (
        {"status": "reviewed", "by": "R0009"} if review == "reviewed" else {"status": "unreviewed"}
    )
    return {"text": "Gracias, todo listo.", "provenance": ["human:R0007"], "review": status}


def silent(segment_):
    """``segment_`` as a completion with no usable speech: no text, but a place in the audio."""
    return {**segment_, "no_speech": 1, "transcript": None, "translation": None}


def segment(sid, track_id, start, end, **fields):
    """A segment as the export serves it: complete and reviewed, unless ``fields`` say otherwise."""
    return {
        "id": sid,
        "track": track_id,
        "language": "en" if track_id == "T0001" else "es",
        "start": start,
        "end": end,
        "completed_at": STAMP,
        "no_speech": 0,
        "translation_stale": 0,
        "transcript": text(),
        "translation": text(),
        **fields,
    }


def detail(*changes, segments=(("SG0001", "T0001", 1.0, 2.0),)):
    """What the export serves for one session, with the ``(key, value)`` pairs ``changes`` in it."""
    served = {
        "id": "SE0001",
        "split": "train",
        "speaker_a": "S0001",
        "speaker_b": "S0002",
        "card": "pharmacy-pickup",
        "card_fill": kept("pharmacy-pickup"),
        "clock_zero": ZERO,
        "tracks": TRACKS,
        "segments": [segment(*spec) for spec in segments],
    }
    for key, value in changes:
        served[key] = copy.deepcopy(value)
    return served


def encode(samples, rate=RATE, fmt="FLAC", subtype="PCM_16"):
    buffer = io.BytesIO()
    sf.write(buffer, samples, rate, format=fmt, subtype=subtype)
    return buffer.getvalue()


def decode(data):
    return sf.read(io.BytesIO(data), dtype="int16")


def track(seconds, rate=RATE, seed=0):
    """A normalised track with a non-zero floor, so silenced samples can be told from kept ones."""
    rng = np.random.default_rng(seed)
    return encode(rng.integers(1000, 3000, round(seconds * rate)).astype(np.int16), rate)


def samples(seconds, start, end, rate=RATE):
    """``[start, end)`` in samples of a track of ``seconds``, rounded outward and clipped."""
    return max(0, math.floor(start * rate)), min(round(seconds * rate), math.ceil(end * rate))


def speakers(*codes):
    return {code: speaker(code) for code in codes}


def build(record, audio=None, codes=CODES):
    """Build the session of ``record`` from ``audio`` by track id: two 8 s tracks unless given."""
    audio = (
        audio if audio is not None else {t["id"]: track(8.0, seed=n) for n, t in enumerate(TRACKS)}
    )
    return assemble.build(record, speakers(*codes), audio.get)


def silenced(data, source, spans):
    """Whether ``data`` equals ``source`` outside ``spans`` and is exactly zero inside each."""
    mask = np.ones(data.size, dtype=bool)
    for start, end in spans:
        first, last = samples(data.size / RATE, start, end)
        mask[first:last] = False
    return np.array_equal(data[mask], source[mask]) and not data[~mask].any()


# The rules that leave a segment out.


def test_a_segment_is_kept_only_when_it_is_complete_and_both_its_texts_were_reviewed():
    for fields, rule in [
        ({"completed_at": None}, assemble.INCOMPLETE),
        (silent(segment("SG0001", "T0001", 1.0, 2.0)), assemble.NO_SPEECH),
        ({"translation_stale": 1}, assemble.STALE),
        ({"transcript": text("unreviewed")}, assemble.UNREVIEWED),
        ({"translation": text("unreviewed")}, assemble.UNREVIEWED),
        ({"translation": None}, assemble.UNREVIEWED),
        ({"transcript": None, "translation": None}, assemble.UNREVIEWED),
    ]:
        one = segment("SG0001", "T0001", 1.0, 2.0)
        one.update({k: v for k, v in fields.items() if k != "id"})
        selection = assemble.select([one], OFFSETS)
        assert selection.kept == [], fields
        assert selection.reasons == {"SG0001": rule}, fields
    # A model draft a reviewer accepted unchanged is already reviewed.
    accepted = segment(
        "SG0001",
        "T0001",
        1.0,
        2.0,
        transcript={
            "text": "Hello.",
            "provenance": ["model:parley-asr@0.1.0"],
            "review": {"status": "reviewed", "by": "R0007"},
        },
    )
    selection = assemble.select([accepted], OFFSETS)
    assert selection.kept == [accepted] and selection.reasons == {}


def test_a_kept_segment_that_a_silenced_window_touches_is_left_out_until_nothing_changes():
    record = detail(
        segments=(
            ("SG0001", "T0001", 1.0, 2.0),  # unreviewed: its window on T0002 is [0.1, 2.1]
            (
                "SG0002",
                "T0002",
                1.5,
                2.6,
            ),  # kept, but touched: out; its window on T0001 is [1.4, 3.5]
            ("SG0003", "T0001", 3.0, 4.0),  # kept, but touched by SG0002: out in the second round
            ("SG0004", "T0002", 4.5, 5.0),  # kept: the latest window on T0002 ends at 4.1
        )
    )
    record["segments"][0].update(transcript=text("unreviewed"))
    selection = assemble.select(record["segments"], OFFSETS)
    assert [s["id"] for s in selection.kept] == ["SG0004"]
    assert selection.reasons == {
        "SG0001": assemble.UNREVIEWED,
        "SG0002": assemble.OVERLAPPED,
        "SG0003": assemble.OVERLAPPED,
    }
    assert selection.counts() == {
        assemble.INCOMPLETE: 0,
        assemble.NO_SPEECH: 0,
        assemble.STALE: 0,
        assemble.UNREVIEWED: 1,
        assemble.OVERLAPPED: 2,
    }


# Silencing the speech of what was left out.


def test_left_out_speech_is_silenced_on_its_own_track_and_on_the_other_at_its_offset():
    record = detail(
        segments=(
            ("SG0001", "T0001", 1.0, 2.0),
            ("SG0002", "T0002", 4.0, 5.0),
            ("SG0003", "T0001", 6.0, 7.0),
        )
    )
    record["segments"][1].update(transcript=text("unreviewed"))
    record["segments"][2] = silent(record["segments"][2])
    audio = {t["id"]: track(8.0, seed=n) for n, t in enumerate(TRACKS)}
    session = build(record, audio)
    own, other = (decode(session.audio[t])[0] for t in ("T0001", "T0002"))
    # T0002 starts 0.4 s after T0001 on the session clock, and a pickup lags by up to half a second.
    # SG0002 on T0002 reaches T0001 at [3.9, 5.9]; SG0003 on T0001 reaches T0002 at [5.1, 7.1].
    assert silenced(own, decode(audio["T0001"])[0], [(3.9, 5.9), (6.0, 7.0)])
    assert silenced(other, decode(audio["T0002"])[0], [(4.0, 5.0), (5.1, 7.1)])
    # The kept segment is still the recording.
    first, last = samples(8.0, 1.0, 2.0)
    assert np.array_equal(own[first:last], decode(audio["T0001"])[0][first:last])
    assert sf.info(io.BytesIO(session.audio["T0001"])).format == "FLAC"


def test_windows_are_clipped_to_the_track():
    # T0001 starts 1.0 s into the session and T0002 0.4 s, so each reaches the other's track.
    record = detail(
        ("tracks", [dict(TRACKS[0], offset=1.0), TRACKS[1]]),
        segments=(
            ("SG0001", "T0002", 0.0, 1.0),
            ("SG0002", "T0001", 7.0, 8.0),
            ("SG0003", "T0001", 3.0, 4.0),
        ),
    )
    record["segments"][0].update(transcript=text("unreviewed"))
    record["segments"][1].update(transcript=text("unreviewed"))
    audio = {t["id"]: track(8.5, seed=n) for n, t in enumerate(TRACKS)}
    session = build(record, audio)
    # SG0001 on T0002 [0, 1] reaches T0001 at [-1.1, 0.9]; SG0002 on T0001 [7, 8] reaches T0002 at
    # [7.1, 9.1], which is past the end of the track.
    assert silenced(
        decode(session.audio["T0001"])[0], decode(audio["T0001"])[0], [(-1.1, 0.9), (7.0, 8.0)]
    )
    assert silenced(
        decode(session.audio["T0002"])[0], decode(audio["T0002"])[0], [(0.0, 1.0), (7.1, 9.1)]
    )


def test_a_window_wholly_before_the_other_track_silences_nothing_on_it():
    # T0002 starts 5.0 s after T0001, so SG0001 [0.2, 0.8] reaches T0002 at [-5.3, -3.7].
    record = detail(
        ("tracks", [TRACKS[0], dict(TRACKS[1], offset=5.0)]),
        segments=(("SG0001", "T0001", 0.2, 0.8), ("SG0002", "T0002", 1.0, 2.0)),
    )
    record["segments"][0].update(transcript=text("unreviewed"))
    audio = {t["id"]: track(8.0, seed=n) for n, t in enumerate(TRACKS)}
    session = build(record, audio)
    # The whole of T0002, the kept segment included, is still the recording.
    assert np.array_equal(decode(session.audio["T0002"])[0], decode(audio["T0002"])[0])
    assert [s["id"] for s in session.record["segments"]] == ["SG0002"]


# The session record.


def test_the_session_record_and_fills_come_from_the_export():
    session = build(
        detail(segments=(("SG0002", "T0002", 3.0, 4.0), ("SG0001", "T0001", 1.0, 2.0))),
        {"T0001": track(8.0), "T0002": track(9.0, seed=1)},
    )
    record = session.record
    assert list(record) == [
        "schema_version",
        "id",
        "scenario_id",
        "date",
        "split",
        "speakers",
        "tracks",
        "segments",
        "licence",
        "provenance",
    ]
    assert (record["schema_version"], record["id"], record["scenario_id"]) == (
        1,
        "SE0001",
        "pharmacy-pickup",
    )
    assert (record["date"], record["split"], record["licence"]) == (DAY, "train", "CC-BY-4.0")
    assert record["speakers"] == [
        {"code": "S0001", "split": "train"},
        {"code": "S0002", "split": "train"},
    ]
    assert record["provenance"] == ["human:S0001", "human:S0002"]
    assert record["tracks"] == [
        {
            "id": "T0001",
            "speaker": "S0001",
            "audio": "audio/SE0001/T0001.flac",
            "codec": "flac",
            "sample_rate": RATE,
            "channels": 1,
            "duration": 8.0,
            "recording": {"device_class": "laptop", "room_noise": "quiet"},
            "provenance": ["human:S0001"],
        },
        {
            "id": "T0002",
            "speaker": "S0002",
            "audio": "audio/SE0001/T0002.flac",
            "codec": "flac",
            "sample_rate": RATE,
            "channels": 1,
            "duration": 9.0,
            "recording": {"device_class": "phone", "room_noise": "moderate"},
            "provenance": ["human:S0002"],
        },
    ]
    assert [s["id"] for s in record["segments"]] == ["SG0001", "SG0002"]
    first, second = record["segments"]
    assert list(first) == [
        "id",
        "track",
        "speaker",
        "language",
        "start",
        "end",
        "transcript",
        "translation",
    ]
    assert (first["track"], first["speaker"], first["language"]) == ("T0001", "S0001", "en")
    assert first["transcript"] == text()
    assert list(first["translation"]) == ["language", "text", "provenance", "review"]
    assert first["translation"] == {**text(), "language": "es"}
    assert (second["language"], second["translation"]["language"]) == ("es", "en")
    # No offset, and nothing of the site's own columns, is in the record.
    assert "offset" not in record["tracks"][0] and "completed_at" not in first
    assert session.fill == kept("pharmacy-pickup")
    assert session.selection.reasons == {}


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        (("card", None), "no room"),
        (("card_fill", None), "no card fill"),
        (
            ("card_fill", kept("front-desk-checkin")),
            "the card fill is not a fill of card pharmacy-pickup",
        ),
        (
            ("card_fill", {"card": "pharmacy-pickup", "details": {"guest": {"kind": "name"}}}),
            "the card fill is not a filled card record",
        ),
        (("clock_zero", None), "no clock zero"),
        (("tracks", []), "no stored track for each speaker"),
        (("tracks", TRACKS[:1]), "no stored track for each speaker"),
        (
            ("tracks", [TRACKS[0], dict(TRACKS[1], speaker="S0001")]),
            "no stored track for each speaker",
        ),
        (("tracks", [TRACKS[0], dict(TRACKS[1], id="T0001")]), "no stored track for each speaker"),
        (("tracks", [dict(TRACKS[0], offset=None), TRACKS[1]]), "T0001 has no offset"),
        (
            ("tracks", [TRACKS[0], dict(TRACKS[1], device_class=None)]),
            "T0002 has no recording conditions",
        ),
        (
            ("tracks", [dict(TRACKS[0], room_noise=None), TRACKS[1]]),
            "T0001 has no recording conditions",
        ),
        (("segments", []), "no segments"),
        (
            ("segments", [segment("SG0001", "T0003", 1.0, 2.0)]),
            "SG0001 is on track T0003, which the recorder did not store",
        ),
        (
            ("segments", [segment("SG0001", "T0001", 1.0, 2.0, transcript=text("unreviewed"))]),
            "no segment is kept",
        ),
    ],
)
def test_a_session_missing_a_required_value_is_left_out_with_the_reason(changes, reason):
    assert build(detail(changes)) == assemble.LeftOut("SE0001", reason)


def test_a_session_whose_audio_cannot_be_used_is_left_out_with_the_reason():
    audio = {t["id"]: track(8.0, seed=n) for n, t in enumerate(TRACKS)}
    short = track(3.0, seed=1)
    cases = [
        ({**audio, "T0002": None}, "T0002 has no normalised track in storage"),
        ({**audio, "T0002": b""}, "T0002: cannot be read"),
        (
            {**audio, "T0002": encode(decode(short)[0], fmt="WAV")},
            "T0002: not a mono 16-bit FLAC track at 16000 Hz or more",
        ),
        (
            {**audio, "T0002": encode(decode(short)[0], subtype="PCM_24")},
            "T0002: not a mono 16-bit FLAC track at 16000 Hz or more",
        ),
        ({**audio, "T0002": short}, "SG0002 is not inside track T0002"),
    ]
    record = detail(segments=(("SG0001", "T0001", 1.0, 2.0), ("SG0002", "T0002", 3.0, 3.5)))
    for files, reason in cases:
        assert assemble.build(record, speakers(*CODES), files.get) == assemble.LeftOut(
            "SE0001", reason
        ), reason


def test_a_session_without_both_speaker_records_is_left_out():
    assert build(detail(), codes=("S0001",)) == assemble.LeftOut(
        "SE0001", "no speaker record for S0002"
    )


# Reading the export and writing the originals.


class FakeExport:
    """What the export Worker serves, in memory: ``None`` for a session it does not offer."""

    def __init__(self, sessions, codes=CODES):
        self.sessions = sessions
        self.codes = codes
        self.reads = []

    def index(self):
        self.reads.append("index")
        return {
            "speakers": [speaker(code) for code in self.codes],
            "sessions": [{"id": sid} for sid in self.sessions],
        }

    def session(self, sid):
        self.reads.append(("session", sid))
        return self.sessions[sid]

    def audio(self, sid, track_id):
        self.reads.append(("audio", sid, track_id))
        return track(8.0, seed=ord(track_id[-1]))


def two_sessions():
    return {"SE0001": detail(), "SE0002": detail(("id", "SE0002"), ("card", None)), "SE0003": None}


def test_collect_reads_each_session_the_export_offers_and_fetches_audio_only_where_needed():
    source = FakeExport(two_sessions())
    report = assemble.collect(source)
    assert [s.record["id"] for s in report.written] == ["SE0001"]
    assert report.left_out == [
        assemble.LeftOut("SE0002", "no room"),
        assemble.LeftOut("SE0003", "no longer exportable"),
    ]
    assert source.reads == [
        "index",
        ("session", "SE0001"),
        ("audio", "SE0001", "T0001"),
        ("audio", "SE0001", "T0002"),
        ("session", "SE0002"),
        ("session", "SE0003"),
    ]


def files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def test_write_leaves_a_directory_that_passes_the_dataset_check_and_the_screen(tmp_path):
    report = assemble.collect(FakeExport(two_sessions()))
    out, fills = tmp_path / "originals", tmp_path / "private" / "fills"
    assemble.write(report, out, fills, assemble.Release("parley", "0.1.0", DAY))
    assert files(out) == FILES
    assert [p.name for p in fills.iterdir()] == ["SE0001.json"]
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == {
        "schema_version": 1,
        "name": "parley",
        "version": "0.1.0",
        "date": DAY,
        "licence": "CC-BY-4.0",
        "items": [
            {
                "id": "SE0001",
                "path": "sessions/SE0001.json",
                "split": "train",
                "licence": "CC-BY-4.0",
                "provenance": ["human:S0001", "human:S0002"],
            }
        ],
    }
    assert json.loads((fills / "SE0001.json").read_text(encoding="utf-8")) == kept(
        "pharmacy-pickup"
    )
    assert check_manifests([out / "manifest.json"]).problems == []
    assert screen_release(out, tmp_path / "state", fills) == []


def test_speaker_records_are_written_only_for_speakers_of_an_included_session(tmp_path):
    report = assemble.collect(FakeExport(two_sessions(), codes=(*CODES, "S0003")))
    assemble.write(
        report, tmp_path / "originals", tmp_path / "fills", assemble.Release("parley", "0.1.0", DAY)
    )
    assert sorted(p.name for p in (tmp_path / "originals" / "speakers").iterdir()) == [
        "S0001.json",
        "S0002.json",
    ]


def test_write_refuses_a_directory_that_holds_something(tmp_path):
    report = assemble.collect(FakeExport(two_sessions()))
    out, fills = tmp_path / "originals", tmp_path / "fills"
    for target in (out, fills):
        target.mkdir()
        (target / "earlier.txt").write_text("earlier", encoding="utf-8")
        with pytest.raises(assemble.Refused, match=re.escape(str(target))):
            assemble.write(report, out, fills, assemble.Release("parley", "0.1.0", DAY))
        (target / "earlier.txt").unlink()
    assert not (out / "manifest.json").exists()


def test_write_keeps_prepared_directories_and_stages_the_payload(tmp_path, monkeypatch):
    report = assemble.collect(FakeExport(two_sessions()))
    out, fills = tmp_path / "originals", tmp_path / "fills"
    out.mkdir(mode=0o700)
    fills.mkdir(mode=0o700)
    before = [path.stat() for path in (out, fills)]
    write_json, seen = assemble._write_json, []

    def writing(path, document):
        seen.append(path)
        for target in (out, fills):
            # The payout exporter recognizes this name while either destination is reserved.
            reservation = target / ".parley-assembling"
            assert list(target.iterdir()) == [reservation]
            assert reservation.stat().st_mode & 0o777 == 0o700
        write_json(path, document)

    monkeypatch.setattr(assemble, "_write_json", writing)
    assemble.write(report, out, fills, assemble.Release("parley", "0.1.0", DAY))

    assert seen
    assert files(out) == FILES
    for target, original in zip((out, fills), before, strict=True):
        assert os.path.samestat(target.stat(), original)
        assert target.stat().st_mode & 0o777 == 0o700
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fills", "originals"]


@pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("setfacl", "getfacl")), reason="needs POSIX ACL tools"
)
def test_existing_access_and_default_acls_apply_to_the_originals(tmp_path):
    out, fills = tmp_path / "originals", tmp_path / "fills"
    out.mkdir(mode=0o700)
    # Only the named group may read. Copying the mode alone grants access to the owning group.
    acl = "g::---,g:42424:r-x,d:u::rwx,d:g::---,d:g:42424:r-x,d:o::---"
    subprocess.run(["setfacl", "-m", acl, out], check=True)

    def get_acl(path):
        return subprocess.check_output(["getfacl", "-cpn", path])

    before = get_acl(out)
    reference = out / "reference"
    reference.touch()
    inherited = get_acl(reference)
    reference.unlink()
    report = assemble.collect(FakeExport(two_sessions()))
    assemble.write(report, out, fills, assemble.Release("parley", "0.1.0", DAY))
    assert get_acl(out) == before
    assert get_acl(out / "manifest.json") == inherited
    assert get_acl(out / "sessions" / "SE0001.json") == inherited


def test_prepared_directories_under_a_read_only_parent_are_writable(tmp_path):
    parent = tmp_path / "prepared"
    out, fills = parent / "originals", parent / "fills"
    out.mkdir(parents=True)
    fills.mkdir()
    parent.chmod(0o555)
    try:
        if os.access(parent, os.W_OK):
            pytest.skip("the current user can write to a read-only directory")
        report = assemble.collect(FakeExport(two_sessions()))
        assemble.write(report, out, fills, assemble.Release("parley", "0.1.0", DAY))
        assert files(out) == FILES
        assert screen_release(out, tmp_path / "state", fills) == []
    finally:
        parent.chmod(0o755)


@pytest.mark.parametrize("destination", ["originals", "fills"])
def test_a_publish_conflict_preserves_the_other_file_and_can_be_retried(
    tmp_path, monkeypatch, destination
):
    report = assemble.collect(FakeExport(two_sessions()))
    out, fills = tmp_path / "originals", tmp_path / "fills"
    out.mkdir()
    fills.mkdir()
    conflict = tmp_path / destination / "payout.csv"
    release = assemble.Release("parley", "0.1.0", DAY)
    write_json = assemble._write_json

    def writing(path, document):
        conflict.write_text("private", encoding="utf-8")
        write_json(path, document)

    with monkeypatch.context() as patch:
        patch.setattr(assemble, "_write_json", writing)
        with pytest.raises(assemble.Refused, match="new or empty"):
            assemble.write(report, out, fills, release)

    assert conflict.read_text() == "private"
    conflict.unlink()
    assert not list(out.iterdir()) and not list(fills.iterdir())
    assemble.write(report, out, fills, release)
    assert screen_release(out, tmp_path / "state", fills) == []


@pytest.mark.parametrize("shared", ["originals", "fills", "both"])
def test_interleaved_assemblies_preserve_the_winning_session_and_fill(
    tmp_path, monkeypatch, shared
):
    winner = assemble.collect(FakeExport(two_sessions()))
    card = "front-desk-checkin"
    loser = assemble.collect(
        FakeExport({"SE0001": detail(("card", card), ("card_fill", kept(card)))})
    )
    out, fills = tmp_path / "originals", tmp_path / "fills"
    other_out = tmp_path / "other-originals" if shared == "fills" else out
    other_fills = tmp_path / "other-fills" if shared == "originals" else fills
    release = assemble.Release("parley", "0.1.0", DAY)
    check = assemble.check_directories

    def interleave(target, saved):
        check(target, saved)
        # Both runs observed empty destinations. The winner publishes before the loser writes.
        monkeypatch.setattr(assemble, "check_directories", check)
        assemble.write(winner, out, fills, release)

    monkeypatch.setattr(assemble, "check_directories", interleave)
    with pytest.raises(assemble.Refused):
        assemble.write(loser, other_out, other_fills, release)
    assert json.loads((fills / "SE0001.json").read_text()) == kept("pharmacy-pickup")
    assert screen_release(out, tmp_path / "state", fills) == []
    if other_out != out:
        assert files(other_out) == []
    if other_fills != fills:
        assert files(other_fills) == []


def test_failure_publishing_the_manifest_rolls_back_the_originals_and_fills(tmp_path, monkeypatch):
    out, fills = tmp_path / "originals", tmp_path / "fills"
    report = assemble.collect(FakeExport(two_sessions()))
    release = assemble.Release("parley", "0.1.0", DAY)
    rename = Path.rename

    def fail_manifest(source, target):
        if target == out / "manifest.json":
            assert (fills / "SE0001.json").is_file()
            raise OSError("manifest write failed")
        return rename(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail_manifest)
        with pytest.raises(OSError, match="manifest write failed"):
            assemble.write(report, out, fills, release)
    assert not list(out.iterdir()) and not list(fills.iterdir())
    assemble.write(report, out, fills, release)
    assert screen_release(out, tmp_path / "state", fills) == []


def test_the_fills_never_go_inside_the_originals_nor_the_originals_inside_the_fills(tmp_path):
    report = assemble.collect(FakeExport(two_sessions()))
    release = assemble.Release("parley", "0.1.0", DAY)
    for out, fills in (
        (tmp_path / "originals", tmp_path / "originals" / "fills"),
        (tmp_path / "private" / "fills", tmp_path / "private"),
        (tmp_path / "a" / ".." / "originals", tmp_path / "originals" / "fills"),
    ):
        with pytest.raises(assemble.Refused, match="outside the originals"):
            assemble.write(report, out, fills, release)
    assert list(tmp_path.iterdir()) == [], "nothing is written for a refused pair of directories"


def test_the_command_refuses_the_fills_inside_the_originals_before_it_reads_the_export(
    tmp_path, capsys
):
    reads = []

    def transport(url, headers):
        reads.append(url)
        return 404, b""

    assert (
        main(
            [
                "assemble",
                ORIGIN,
                "--name",
                "parley",
                "--version",
                "0.1.0",
                "--date",
                DAY,
                "--out",
                str(tmp_path / "originals"),
                "--fills",
                str(tmp_path / "originals" / "fills"),
            ],
            token=TOKEN,
            transport=transport,
        )
        == 1
    )
    assert reads == []
    assert "outside the originals" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["Parley", "parley release", "parley/", ""])
def test_a_release_name_is_a_slug(name):
    with pytest.raises(ValueError, match="name"):
        assemble.Release(name, "0.1.0", DAY)


@pytest.mark.parametrize("version", ["1", "1.0", "v1.0.0", "1.0.0.0", ""])
def test_a_release_version_is_three_numbers(version):
    with pytest.raises(ValueError, match="version"):
        assemble.Release("parley", version, DAY)


@pytest.mark.parametrize("date", ["2026-13-01", "23-12-2026", "2026-12-23T00:00:00Z", ""])
def test_a_release_date_is_a_day(date):
    with pytest.raises(ValueError, match="date"):
        assemble.Release("parley", "0.1.0", date)


# The export Worker's routes, read with its credential.


def fake_transport(sessions, codes=CODES, status=200):
    """A transport that answers like the export Worker, with ``status`` for everything it serves."""
    replies = {
        "/export": json.dumps(
            {"speakers": [speaker(c) for c in codes], "sessions": [{"id": sid} for sid in sessions]}
        ).encode(),
        **{f"/export/{sid}": json.dumps(record).encode() for sid, record in sessions.items()},
        **{f"/export/SE0001/{t}.flac": track(2.0) for t in OFFSETS},
    }

    def send(url, headers):
        path = urllib.parse.urlsplit(url).path
        if path not in replies:
            return 404, b""
        return status, replies[path]

    return send


def test_the_export_is_read_with_its_credential_from_its_routes():
    reads = []
    reply = fake_transport({"SE0001": detail()})

    def send(url, headers):
        reads.append((url, headers))
        return reply(url, headers)

    source = export.Export(ORIGIN + "/", TOKEN, send)
    assert [s["id"] for s in source.index()["sessions"]] == ["SE0001"]
    assert source.session("SE0001")["id"] == "SE0001"
    assert decode(source.audio("SE0001", "T0002"))[1] == RATE
    assert reads == [
        (ORIGIN + "/export", {"Authorization": "Bearer " + TOKEN}),
        (ORIGIN + "/export/SE0001", {"Authorization": "Bearer " + TOKEN}),
        (ORIGIN + "/export/SE0001/T0002.flac", {"Authorization": "Bearer " + TOKEN}),
    ]


def test_a_missing_session_or_track_is_none_and_a_refusal_or_failure_is_an_error():
    source = export.Export(ORIGIN, TOKEN, fake_transport({"SE0001": detail()}))
    assert source.session("SE0002") is None
    assert source.audio("SE0001", "T0009") is None
    for status, error in [
        (403, export.Refused),
        (500, export.ExportError),
        (302, export.ExportError),
    ]:
        source = export.Export(ORIGIN, TOKEN, fake_transport({"SE0001": detail()}, status=status))
        with pytest.raises(error):
            source.index()

    def unreachable(url, headers):
        raise OSError("connection refused")

    with pytest.raises(export.ExportError, match="connection refused"):
        export.Export(ORIGIN, TOKEN, unreachable).index()


def test_the_credential_goes_only_to_the_export_worker_over_https_or_loopback():
    for endpoint in (
        "http://export.example.test",
        "ftp://export.example.test",
        "https://user:pass@export.example.test",
        "export.example.test",
        "https://export.example.test/export",
    ):
        with pytest.raises(export.ExportError):
            export.Export(endpoint, TOKEN, fake_transport({}))
    assert (
        export.Export("http://127.0.0.1:8000", TOKEN, fake_transport({})).index()["sessions"] == []
    )
    assert (
        export.Export("http://localhost:8000", TOKEN, fake_transport({})).index()["sessions"] == []
    )


class Redirect(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(302)
        self.send_header("Location", "/elsewhere")
        self.end_headers()

    def log_message(self, *args):
        pass


def test_the_default_transport_follows_no_redirect_with_the_credential():
    server = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        source = export.Export(f"http://127.0.0.1:{server.server_port}", TOKEN)
        with pytest.raises(export.ExportError, match="redirect"):
            source.index()
    finally:
        server.shutdown()
        server.server_close()


# The command.


def command(target, token=TOKEN, transport=None):
    return main(
        [
            "assemble",
            ORIGIN,
            "--name",
            "parley",
            "--version",
            "0.1.0",
            "--date",
            DAY,
            "--out",
            str(target / "originals"),
            "--fills",
            str(target / "fills"),
        ],
        token=token,
        transport=transport,
    )


def test_the_command_reports_what_it_wrote_and_what_each_rule_removed(tmp_path, capsys):
    record = detail(
        segments=(
            ("SG0001", "T0001", 1.0, 2.0),
            ("SG0002", "T0002", 4.0, 5.0),
            ("SG0003", "T0001", 6.0, 7.0),
            ("SG0004", "T0002", 7.5, 7.9),
            ("SG0005", "T0001", 2.5, 3.0),
        )
    )
    record["segments"][1].update(transcript=text("unreviewed"))
    record["segments"][2] = silent(record["segments"][2])
    record["segments"][3].update(completed_at=None)
    record["segments"][4].update(translation_stale=1)
    # No window reaches SG0001 on T0001 [1, 2]: SG0002 reaches it at [3.9, 5.9] and SG0004 at
    # [7.4, 8.3].
    sessions = {"SE0001": record, "SE0002": {**copy.deepcopy(record), "id": "SE0002", "card": None}}
    assert command(tmp_path, transport=fake_transport(sessions)) == 0
    out = capsys.readouterr().out
    assert out.splitlines() == [
        "SE0001: written with 1 of 5 segments; left out: 1 incomplete, 1 no speech, "
        "1 stale translation, 1 unreviewed, 0 overlapped",
        "SE0002: left out: no room",
        f"1 session and 2 speaker records written to {tmp_path / 'originals'}; "
        f"fills in {tmp_path / 'fills'}",
    ]
    assert files(tmp_path / "originals") == FILES


def test_the_command_writes_nothing_and_exits_1_when_no_session_is_left(tmp_path, capsys):
    assert command(tmp_path, transport=fake_transport({"SE0001": detail(("card", None))})) == 1
    assert not (tmp_path / "originals").exists() and not (tmp_path / "fills").exists()
    printed = capsys.readouterr()
    assert "SE0001: left out: no room" in printed.out
    assert "No session is left" in printed.err


def test_the_command_exits_1_when_the_export_refuses_its_credential(tmp_path, capsys):
    assert command(tmp_path, transport=fake_transport({"SE0001": detail()}, status=403)) == 1
    assert not (tmp_path / "originals").exists()
    assert "refused" in capsys.readouterr().err


@pytest.mark.parametrize("token", [None, "", "   "])
def test_the_command_needs_a_credential(tmp_path, monkeypatch, token):
    monkeypatch.delenv("EXPORT_TOKEN", raising=False)
    with pytest.raises(SystemExit) as stopped:
        command(tmp_path, token=token, transport=fake_transport({}))
    assert stopped.value.code == 2
    assert not (tmp_path / "originals").exists()


def test_the_command_reads_the_credential_from_the_environment_or_a_file(tmp_path, monkeypatch):
    monkeypatch.delenv("EXPORT_TOKEN", raising=False)
    argv = [
        "assemble",
        ORIGIN,
        "--name",
        "parley",
        "--version",
        "0.1.0",
        "--date",
        DAY,
        "--out",
        str(tmp_path / "originals"),
        "--fills",
        str(tmp_path / "fills"),
    ]
    with pytest.raises(SystemExit):
        main(
            argv + ["--token-file", str(tmp_path / "absent")],
            transport=fake_transport({"SE0001": detail()}),
        )
    assert not (tmp_path / "originals").exists()
    (tmp_path / "token").write_text(TOKEN + "\n", encoding="utf-8")
    run = main(
        argv + ["--token-file", str(tmp_path / "token")],
        transport=fake_transport({"SE0001": detail()}),
    )
    assert run == 0
    assert files(tmp_path / "originals") == FILES
    shutil.rmtree(tmp_path / "originals")
    shutil.rmtree(tmp_path / "fills")
    monkeypatch.setenv("EXPORT_TOKEN", TOKEN)
    assert main(argv, transport=fake_transport({"SE0001": detail()})) == 0


def test_the_command_refuses_arguments_that_are_not_a_release(tmp_path):
    for flag, value in (("--name", "Parley"), ("--version", "1.0"), ("--date", "23-12-2026")):
        argv = [
            "assemble",
            ORIGIN,
            "--name",
            "parley",
            "--version",
            "0.1.0",
            "--date",
            DAY,
            "--out",
            str(tmp_path / "originals"),
            "--fills",
            str(tmp_path / "fills"),
        ]
        argv[argv.index(flag) + 1] = value
        with pytest.raises(SystemExit) as stopped:
            main(argv, token=TOKEN, transport=fake_transport({}))
        assert stopped.value.code == 2
    assert not (tmp_path / "originals").exists()


# End to end: the site's own storage, import and review code behind the export Worker.


needs_site = pytest.mark.skipif(
    shutil.which("node") is None or not (SITE / "node_modules" / "wrangler").exists(),
    reason="needs Node and the site's dependencies (npm ci in site/)",
)
# T0001 is the session clock and T0002 starts 0.4 s later. Kept: SG0001, SG0002, SG0006. Left out:
# SG0003 (unreviewed), SG0004 (no speech), SG0005 (incomplete), SG0008 (stale translation) and
# SG0007, a reviewed reply that SG0008's window on T0002 [8.6, 10.6] touches.
SEGMENTS = [
    ("SG0001", "T0001", 0.5, 1.5, "reviewed"),
    ("SG0002", "T0002", 5.6, 6.4, "reviewed"),
    ("SG0003", "T0001", 4.0, 5.0, "unreviewed"),
    ("SG0004", "T0002", 3.2, 4.0, "no_speech"),
    ("SG0005", "T0001", 8.0, 9.0, "incomplete"),
    ("SG0006", "T0002", 1.9, 2.6, "reviewed"),
    ("SG0007", "T0002", 10.0, 11.0, "reviewed"),
    ("SG0008", "T0001", 9.5, 10.5, "stale"),
]
KEPT = ("SG0001", "SG0002", "SG0006")
UPLOAD_RATE = 48000
SECONDS = 12.0
PAYOUT_RATE = "987.654321"
PAYOUT_AMOUNT = "197.53"  # 12 seconds at the fixture's per-minute rate, rounded to cents


def store(root):
    """A private store for one session, as ingest writes it, and the two uploads the recorder made.

    Each track is a non-zero floor with a louder burst over each segment, so a silenced sample can
    be told from a kept one. Returns the paths of the ingest result and of the two uploads.
    """
    rng = np.random.default_rng(7)
    floor = rng.integers(1000, 3000, round(SECONDS * UPLOAD_RATE)).astype(np.int16)
    bursts = {}
    for track_id in OFFSETS:
        spans = [(start, end) for _, tid, start, end, _ in SEGMENTS if tid == track_id]
        bursts[track_id] = spans
        upload = floor.copy()
        normal = (floor[::3] + 1000).astype(np.int16)
        for start, end in spans:
            for data, rate in ((upload, UPLOAD_RATE), (normal, RATE)):
                first, last = math.floor(start * rate), math.ceil(end * rate)
                data[first:last] = (np.arange(last - first) % 997 + 8000).astype(np.int16)
        (root / "upload").mkdir(parents=True, exist_ok=True)
        sf.write(root / "upload" / f"{track_id}.wav", upload, UPLOAD_RATE, subtype="PCM_16")
        copy = root / "store" / "audio" / "SE0001" / track_id / "normalised.flac"
        copy.parent.mkdir(parents=True, exist_ok=True)
        sf.write(copy, normal, RATE, subtype="PCM_16")
    result = root / "store" / "ingest" / "SE0001.json"
    result.parent.mkdir(parents=True, exist_ok=True)
    result.write_text(
        json.dumps(
            {
                "ingest_version": 1,
                "session": "SE0001",
                "licence": "CC-BY-4.0",
                "tracks": [
                    {
                        "id": track_id,
                        "speaker": code,
                        "language": language,
                        "audio": f"audio/SE0001/{track_id}/normalised.flac",
                        "codec": "flac",
                        "sample_rate": RATE,
                        "channels": 1,
                        "duration": SECONDS,
                        "original": {"duration": SECONDS},
                    }
                    for track_id, code, language in (
                        ("T0001", "S0001", "en"),
                        ("T0002", "S0002", "es"),
                    )
                ],
                "segments": [
                    {
                        "id": sid,
                        "track": track_id,
                        "speaker": "S0001" if track_id == "T0001" else "S0002",
                        "language": "en" if track_id == "T0001" else "es",
                        "start": start,
                        "end": end,
                    }
                    for sid, track_id, start, end, _ in SEGMENTS
                ],
            }
        ),
        encoding="utf-8",
    )
    return result


@needs_site
def test_from_local_site_data_the_command_writes_originals_that_pass_the_checks(tmp_path, capsys):
    result = store(tmp_path)
    plan = {
        "token": TOKEN,
        "card": "pharmacy-pickup",
        "clock_zero": ZERO,
        "tracks": [
            {
                "id": "T0001",
                "speaker": "S0001",
                "language": "en",
                "duration": SECONDS,
                "offset": 0.0,
                "device_class": "laptop",
                "room_noise": "quiet",
            },
            {
                "id": "T0002",
                "speaker": "S0002",
                "language": "es",
                "duration": SECONDS,
                "offset": 0.4,
                "device_class": "phone",
                "room_noise": "moderate",
            },
        ],
        "uploads": str(tmp_path / "upload"),
        "result": str(result),
        "payout": {"rate": PAYOUT_RATE, "amount": PAYOUT_AMOUNT},
        "segments": {sid: state for sid, _, _, _, state in SEGMENTS},
        # A session with a speaker who withdrew after the import: its audio is still in storage.
        "withdrawn": {
            "code": "S0003",
            "other": "S0002",
            "file": str(result.parent.parent / "audio" / "SE0001" / "T0001" / "normalised.flac"),
        },
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    log = (tmp_path / "fixture.log").open("w", encoding="utf-8")
    fixture = subprocess.Popen(
        ["node", "test/assemble-fixture.js", str(tmp_path / "plan.json")],
        cwd=SITE,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=log,
        text=True,
    )
    line = next((line for line in fixture.stdout if line.startswith('{"port"')), None)
    assert line, "the site fixture did not start:\n" + (tmp_path / "fixture.log").read_text()
    served = json.loads(line)
    assert served["clock_zero"] == ZERO, served
    endpoint = f"http://127.0.0.1:{served['port']}"
    try:
        with pytest.raises(export.Refused):
            export.Export(endpoint, "wrong-" + TOKEN).index()
        source = export.Export(endpoint, TOKEN)
        # A withdrawn speaker's session is not offered, and nothing of its audio is served.
        assert [s["code"] for s in source.index()["speakers"]] == list(CODES)
        assert [s["id"] for s in source.index()["sessions"]] == ["SE0001"]
        assert source.session("SE0002") is None
        assert source.audio("SE0002", "T0001") is None
        assert (served["other"], served["stored"]) == ("SE0002", True), served
        originals, fills = tmp_path / "originals", tmp_path / "fills"
        code = main(
            [
                "assemble",
                endpoint,
                "--name",
                "parley",
                "--version",
                "0.1.0",
                "--date",
                DAY,
                "--out",
                str(originals),
                "--fills",
                str(fills),
            ],
            token=TOKEN,
        )
        assert code == 0
    finally:
        fixture.stdin.close()
        try:
            fixture.wait(60)
        except subprocess.TimeoutExpired:
            fixture.kill()
            fixture.wait()
        log.close()

    assert capsys.readouterr().out.splitlines() == [
        "SE0001: written with 3 of 8 segments; left out: 1 incomplete, 1 no speech, "
        "1 stale translation, 1 unreviewed, 1 overlapped",
        f"1 session and 2 speaker records written to {originals}; fills in {fills}",
    ]
    assert files(originals) == FILES
    # The session has payout records and contributor identity. The release carries neither.
    private_values = (
        PAYOUT_RATE.encode(),
        PAYOUT_AMOUNT.encode(),
        b"example.invalid",
        b"pay_directly",
    )
    for name in FILES:
        written_bytes = (originals / name).read_bytes()
        for private in private_values:
            assert private not in written_bytes, name
    assert check_manifests([originals / "manifest.json"]).problems == []
    assert screen_release(originals, tmp_path / "state", fills) == []
    record = json.loads((originals / "sessions" / "SE0001.json").read_text(encoding="utf-8"))
    assert [s["id"] for s in record["segments"]] == list(KEPT)
    assert (record["date"], record["scenario_id"]) == (DAY, "pharmacy-pickup")
    assert (
        json.loads((fills / "SE0001.json").read_text(encoding="utf-8"))["card"] == "pharmacy-pickup"
    )

    # The speech of every left-out segment is silent on both tracks; each kept one is the recording.
    source = {
        t: sf.read(
            result.parent.parent / "audio" / "SE0001" / t / "normalised.flac", dtype="int16"
        )[0]
        for t in OFFSETS
    }
    written = {
        t: decode((originals / "audio" / "SE0001" / f"{t}.flac").read_bytes())[0] for t in OFFSETS
    }
    for track_id in OFFSETS:
        other = "T0002" if track_id == "T0001" else "T0001"
        shift = OFFSETS[other] - OFFSETS[track_id]
        out = [
            span
            for sid, tid, start, end, _ in SEGMENTS
            if tid == track_id and sid not in KEPT
            for span in ((start, end),)
        ]
        reached = [
            (start + shift - 0.5, end + shift + 0.5)
            for sid, tid, start, end, _ in SEGMENTS
            if tid == other and sid not in KEPT
        ]
        assert silenced(written[track_id], source[track_id], out + reached), track_id
    for sid, track_id, start, end, _ in SEGMENTS:
        if sid in KEPT:
            first, last = samples(SECONDS, start, end)
            assert np.array_equal(written[track_id][first:last], source[track_id][first:last]), sid
