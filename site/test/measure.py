"""Read a recorded session the way ingest does and measure what its tracks hold, as JSON.

Usage: python measure.py upload.json '<plan>'. The plan lists the session times to look for the
reference cue around, and for each track the tone sequence its own microphone played.
"""

import json
import sys
from pathlib import Path

import numpy as np

from ingest.audio import decode, seconds
from ingest.pipeline import read_upload

CUE_HZ = 3000


def level(samples, rate, hz):
    """The amplitude of the sine at ``hz`` in ``samples``."""
    turns = np.exp(-2j * np.pi * hz * np.arange(len(samples)) / rate)
    return 2 * abs(np.mean(samples * turns)) if len(samples) else 0.0


def cue_frame(samples, rate, expected):
    """The frame where the cue nearest the frame ``expected`` begins, or None."""
    first = max(0, expected - 2 * rate)
    near = samples[first : expected + 2 * rate]
    turns = np.exp(-2j * np.pi * CUE_HZ * np.arange(len(near)) / rate)
    width = rate // 200
    envelope = 2 * abs(np.convolve(near * turns, np.ones(width) / width, mode="valid"))
    if envelope.max() < 0.1:
        return None
    return first + int(np.argmax(envelope > envelope.max() / 2)) + width // 2


def measure(track, plan, cues):
    decoded = decode(track.source)
    samples, rate = decoded.samples[:, 0], decoded.rate
    slots, own, partner = [], [], []
    for index in range(plan.get("slots", 0)):
        start = plan["start"] + index * plan["slot"] - track.offset
        window = samples[round((start + 0.1) * rate) : round((start + plan["slot"] - 0.1) * rate)]
        levels = [level(window, rate, hz) for hz in plan["tones"]]
        slots.append(int(np.argmax(levels)) if max(levels) > 0.05 else None)
        own.append(max(levels))
        partner.append(max(level(window, rate, hz) for hz in plan["partner"]))
    return {
        "channels": decoded.samples.shape[1],
        "rate": rate,
        "duration": seconds(len(samples), rate),
        "offset": track.offset,
        "cues": [cue_frame(samples, rate, round((at - track.offset) * rate)) for at in cues],
        "slots": slots,
        "own": max(own, default=None),
        "partner": max(partner, default=None),
    }


upload = read_upload(Path(sys.argv[1]))
plan = json.loads(sys.argv[2])
measured = [measure(t, p, plan["cues"]) for t, p in zip(upload.tracks, plan["tracks"], strict=True)]
print(json.dumps(measured))
