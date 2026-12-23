"""The site's track storage hands ingest two tracks and their metadata in the reader's format.

``site/test/handoff-fixture.js`` drives the storage path of the contributor Worker the way a
recorder does and writes the handoff. The existing ingest reader reads the result here.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from ingest import audio, pipeline
from tests.ingest.support import LANGUAGES, RATES, SESSION, T1, T2, upload
from tests.schema.support import REPO

SITE = REPO / "site"
# One stored part holds 8 MiB, which is 87 seconds at 48 kHz: this track arrives in two parts.
LONG_SECONDS = 95
OFFSETS = {T1: 0.0, T2: 0.25}
HANDOFF = {
    "session": SESSION["id"],
    "licence": "CC-BY-4.0",
    "tracks": [
        {"id": T1, "speaker": "S0001", "language": "en", "audio": "T0001.flac", "offset": 0.0},
        {"id": T2, "speaker": "S0002", "language": "es", "audio": "T0002.wav", "offset": 0.25},
    ],
}

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not (SITE / "node_modules" / "wrangler").exists(),
    reason="needs Node and the site's dependencies (npm ci in site/)",
)


def tones(seconds, rate, seed):
    """A synthetic track: three quiet tones. Nothing anyone said."""
    time = np.arange(round(seconds * rate)) / rate
    start = np.random.default_rng(seed).uniform(0, 2 * np.pi, 3)
    return 0.1 * np.sin(2 * np.pi * np.outer([220, 330, 440], time).T + start).mean(axis=1), rate


def test_the_handoff_decodes_together_with_the_ingest_reader(tmp_path):
    source = tmp_path / "upload"
    upload(source, tracks={T2: tones(LONG_SECONDS, RATES[T2], seed=3)}, offsets=OFFSETS)
    originals = {track["id"]: source / Path(track["audio"]).name for track in SESSION["tracks"]}
    plan = {
        "session": SESSION["id"],
        "tracks": [
            {
                "id": track["id"],
                "speaker": track["speaker"],
                "language": LANGUAGES[track["id"]],
                "container": originals[track["id"]].suffix.removeprefix("."),
                "attempt": f"attempt-{number}",
                "file": str(originals[track["id"]]),
                "duration": audio.seconds(
                    sf.info(originals[track["id"]]).frames, RATES[track["id"]]
                ),
                "offset": OFFSETS[track["id"]],
                # The long track loses the acknowledgement of its first part and sends it again.
                "resend": track["id"] == T2,
            }
            for number, track in enumerate(SESSION["tracks"], start=1)
        ],
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    handoff = tmp_path / "handoff"

    run = subprocess.run(
        ["node", "test/handoff-fixture.js", str(tmp_path / "plan.json"), str(handoff)],
        cwd=SITE,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    stored = json.loads(run.stdout)

    assert stored["files"] == ["T0001.flac", "T0002.wav"]
    assert json.loads(Path(stored["manifest"]).read_text(encoding="utf-8")) == HANDOFF
    assert [(track["id"], track["parts"]) for track in stored["stored"]] == [(T1, 1), (T2, 3)]

    handed = pipeline.read_upload(Path(stored["manifest"]))
    assert (handed.session, handed.licence) == (SESSION["id"], "CC-BY-4.0")
    assert [(t.id, t.speaker, t.language, t.offset) for t in handed.tracks] == [
        (T1, "S0001", "en", 0.0),
        (T2, "S0002", "es", 0.25),
    ]
    for track, acknowledgement in zip(handed.tracks, stored["stored"], strict=True):
        original = originals[track.id]
        # Byte for byte the recording, with every frame decodable at the rate it was made.
        assert track.source.read_bytes() == original.read_bytes()
        decoded = audio.decode(track.source)
        info = sf.info(original)
        assert decoded.rate == RATES[track.id]
        assert decoded.samples.shape == (info.frames, info.channels)
        receipt = acknowledgement["receipt"]
        # Under the speaker's own prefix, in a directory of its own for each upload.
        assert re.fullmatch(
            f"tracks/{track.speaker}/{SESSION['id']}/{track.id}/[0-9a-f-]{{36}}/original"
            + re.escape(track.source.suffix),
            receipt["audio"],
        )
        assert receipt["size"] == original.stat().st_size
        assert receipt["duration"] == audio.seconds(info.frames, info.samplerate)
        assert receipt["offset"] == OFFSETS[track.id]
