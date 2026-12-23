"""A synthetic release with generated audio, a saved fill and helpers for the review record."""

import copy
import datetime as dt
import json
from pathlib import Path

import numpy as np
import soundfile as sf

from scenarios.card import CARDS_DIR, load_card
from scenarios.details import fill, record
from screening.apply import apply_release
from screening.screen import screen_session
from screening.state import (
    EXCLUDED,
    Exclusion,
    Partner,
    save_state,
    state_path,
)
from screening.state import (
    INTERVAL as INTERVAL_MODE,
)
from screening.state import (
    NO_PICKUP as NO_PICKUP_MODE,
)
from screening.state import (
    OFFSET as OFFSET_MODE,
)

TODAY = dt.date(2026, 12, 22)
SEED = 3
REVIEWER = "R0007"
STAMP = "2026-12-22T15:00:00Z"
PICKUP = 0.5
SPEAKER = {"T0001": "S0001", "T0002": "S0002"}

DEFAULT_SEGMENTS = (
    {
        "id": "SG0001",
        "track": "T0001",
        "language": "en",
        "start": 0.5,
        "end": 2.5,
        "text": "Hi, I'm Ethan Salazar. Call me at 555-0164 if you need me.",
        "translation": "Hola, soy Ethan Salazar. Llámame al 555-0164 si me necesitas.",
    },
    {
        "id": "SG0002",
        "track": "T0002",
        "language": "es",
        "start": 3.5,
        "end": 5.0,
        "text": "Gracias. Su receta está lista.",
        "translation": "Thanks. Your prescription is ready.",
    },
    {
        "id": "SG0003",
        "track": "T0001",
        "language": "en",
        "start": 3.5,
        "end": 5.0,
        "text": "Great, see you on Monday.",
        "translation": "Perfecto, nos vemos el lunes.",
    },
)


def kept(card_id="front-desk-checkin", seed=SEED):
    """The record a session keeps of its filled card."""
    return record(fill(load_card(CARDS_DIR / f"{card_id}.yml"), seed=seed, today=TODAY))


DEFAULT_FILL = kept()


def segment(spec):
    """A segment record from a short spec: id, track, language, start, end, text and translation."""
    speaker = SPEAKER[spec["track"]]
    return {
        "id": spec["id"],
        "track": spec["track"],
        "speaker": speaker,
        "language": spec["language"],
        "start": spec["start"],
        "end": spec["end"],
        "transcript": {
            "text": spec["text"],
            "provenance": [f"human:{speaker}"],
            "review": {"status": "unreviewed"},
        },
        "translation": {
            "language": "es" if spec["language"] == "en" else "en",
            "text": spec["translation"],
            "provenance": ["human:R0008"],
            "review": {"status": "reviewed", "by": REVIEWER},
        },
    }


def session(sid="SE0001", specs=DEFAULT_SEGMENTS, durations=(6.0, 6.5), rates=(16000, 48000)):
    """A session whose tracks hold every segment's speech, and a quieter pickup on the other track.

    The pickup sits ``PICKUP`` seconds later than the speech it copies, so the two tracks have a
    known offset and no shared clock. Every sample outside speech is its own index, so untouched
    audio can be told from changed audio.
    """
    tracks = [
        {
            "id": "T0001",
            "speaker": "S0001",
            "audio": f"audio/{sid}/T0001.flac",
            "codec": "flac",
            "sample_rate": rates[0],
            "channels": 1,
            "duration": durations[0],
            "recording": {"device_class": "laptop", "room_noise": "quiet"},
            "provenance": ["human:S0001"],
        },
        {
            "id": "T0002",
            "speaker": "S0002",
            "audio": f"audio/{sid}/T0002.wav",
            "codec": "wav",
            "sample_rate": rates[1],
            "channels": 1,
            "duration": durations[1],
            "recording": {"device_class": "phone", "room_noise": "moderate"},
            "provenance": ["human:S0002"],
        },
    ]
    return {
        "schema_version": 1,
        "id": sid,
        "scenario_id": "front-desk-checkin",
        "date": "2026-12-22",
        "split": "train",
        "speakers": [
            {"code": "S0001", "split": "train"},
            {"code": "S0002", "split": "train"},
        ],
        "tracks": tracks,
        "segments": [segment(spec) for spec in specs],
        "licence": "CC-BY-4.0",
        "provenance": ["human:S0001", "human:S0002"],
    }


def speaker(code="S0001", split="train"):
    return {
        "schema_version": 1,
        "code": code,
        "split": split,
        "first_language": "en",
        "region": "Placeholder region",
        "age_band": "25-34",
        "licence": "CC-BY-4.0",
        "provenance": [f"human:{code}"],
    }


def samples(record, track):
    """The samples of one track of ``record``: a ramp, speech on its track, pickup on the other."""
    spec = {t["id"]: t for t in record["tracks"]}[track]
    rate = spec["sample_rate"]
    data = (np.arange(round(spec["duration"] * rate)) % 997).astype(np.int16)
    for seg in record["segments"]:
        other = "T0002" if seg["track"] == "T0001" else "T0001"
        for owner, shift, level in ((seg["track"], 0.0, 1000), (other, PICKUP, -1000)):
            if owner != track:
                continue
            first = int(seg["start"] * rate) + int(shift * rate)
            last = int(np.ceil(seg["end"] * rate)) + int(shift * rate)
            data[first:last] = (level + np.arange(last - first) % 997).astype(np.int16)
    return data


def eight_bit(data):
    """``data`` as an 8-bit track holds it: every sample a whole step of 256, and none clipped."""
    return (data // 16 * 256).astype(np.int16)


def write_audio(path, data, rate, subtype="PCM_16"):
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(
        str(path),
        eight_bit(data) if subtype in ("PCM_S8", "PCM_U8") else data,
        rate,
        subtype=subtype,
    )


def read_audio(path):
    data, rate = sf.read(str(path), dtype="int16")
    return data, rate


def write_json(path, document):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_release(root, sessions, codes=("S0001", "S0002"), subtypes=None):
    """Write a release holding ``sessions`` with generated audio, and return its directory.

    ``subtypes`` names the sample encoding of a track by its id; any other track is 16-bit.
    """
    root = Path(root)
    items = [
        {key: s[key] for key in ("id", "split", "licence", "provenance")}
        | {"path": f"sessions/{s['id']}.json"}
        for s in sessions
    ]
    write_json(
        root / "manifest.json",
        {
            "schema_version": 1,
            "name": "parley-test",
            "version": "0.0.0",
            "date": "2026-12-22",
            "licence": "CC-BY-4.0",
            "items": items,
        },
    )
    for code in codes:
        write_json(root / "speakers" / f"{code}.json", speaker(code))
    for one in sessions:
        write_json(root / "sessions" / f"{one['id']}.json", one)
        for track in one["tracks"]:
            write_audio(
                root / track["audio"],
                samples(one, track["id"]),
                track["sample_rate"],
                (subtypes or {}).get(track["id"], "PCM_16"),
            )
    return root


def write_fills(root, fills):
    """Write each session's kept fill, ``{session id: record}``, under ``root/fills``; return it."""
    for sid, fill_record in fills.items():
        write_json(Path(root) / "fills" / f"{sid}.json", fill_record)
    return Path(root) / "fills"


def changed(document, *mutations):
    """A copy of ``document`` with the ``(path, value)`` pairs in ``mutations`` written into it."""
    copied = copy.deepcopy(document)
    for path, value in mutations:
        target = copied
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = value
    return copied


def texts(record):
    """``{segment id: {"transcript": text, "translation": text}}`` of a session record."""
    return {
        s["id"]: {f: s[f]["text"] for f in ("transcript", "translation")}
        for s in record["segments"]
    }


def resolve(state, disposition, flags=None, partner=None, by=REVIEWER, at=STAMP):
    """Record a reviewer's ``disposition`` on ``flags`` (all by default); return ``state``.

    ``partner`` is ``NO_PICKUP``, an offset in seconds, or a verified ``(start, end)`` on the other
    track; it is recorded for every segment a flag of ``flags`` sits on. As the command does, a
    confirmation also excludes the recording.
    """
    flags = state.flags if flags is None else flags
    for flag in flags:
        flag.disposition, flag.by, flag.at = disposition, by, at
    if disposition == EXCLUDED and state.exclusion is None:
        state.exclusion = Exclusion(by, at)
    if partner is not None:
        for segment in {flag.segment for flag in flags}:
            state.partners[segment] = other_track(partner, by, at)
    return state


def other_track(partner, by=REVIEWER, at=STAMP):
    """A ``Partner`` from ``NO_PICKUP``, an offset in seconds, or a verified ``(start, end)``."""
    mode = (
        NO_PICKUP_MODE
        if partner == NO_PICKUP_MODE
        else OFFSET_MODE
        if isinstance(partner, (int, float))
        else INTERVAL_MODE
    )
    return Partner(
        mode,
        by,
        at,
        offset=float(partner) if mode == OFFSET_MODE else 0.0,
        start=partner[0] if mode == INTERVAL_MODE else 0.0,
        end=partner[1] if mode == INTERVAL_MODE else 0.0,
    )


def settle(state, disposition, partner=None, by=REVIEWER, at=STAMP):
    """Record a reviewer's ``disposition`` on every held decision of ``state``; return ``state``."""
    for hold in state.holds:
        hold.disposition, hold.by, hold.at = disposition, by, at
        if partner is not None:
            hold.partner = other_track(partner, by, at)
    return state


def build(root, record, kept_record=DEFAULT_FILL, decide=None, subtypes=None):
    """Screen ``record`` against ``kept_record``, let ``decide`` resolve its flags, and apply them.

    Returns ``(originals, state dir, candidate, problems)``, each written under ``root``.
    """
    originals = write_release(Path(root) / "originals", [record], subtypes=subtypes)
    state = screen_session(record, kept_record)
    if decide:
        decide(state)
    states = Path(root) / "state"
    save_state(state, state_path(states, record["id"]))
    candidate = Path(root) / "candidate"
    return originals, states, candidate, apply_release(originals, states, candidate)
