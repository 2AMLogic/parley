"""Find where someone is speaking on a track, from band energy and spectral flatness.

This is signal processing only. No trained model is involved, so nothing here has training data
whose licence would need checking (``CLAUDE.md`` rule 2). The method is in ``docs/ingest.md``.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ingest.audio import RATE, seconds

HOP_SECONDS = 0.01  # one decision per 10 ms
FRAME_SECONDS = 0.025  # taken from the 25 ms around it
BAND_HZ = (300.0, 4000.0)  # where speech carries its energy; hum and rumble lie below
NOISE_PERCENTILE = 10  # the level a track is under a tenth of the time is its noise floor
MARGIN_DB = 6.0  # speech is at least this far above the noise floor
MIN_DBFS = -65.0  # and never quieter than this
MAX_FLATNESS = 0.35  # speech has peaks in its spectrum; noise is flat (white noise: about 0.56)
MIN_RUN_SECONDS = 0.05  # a shorter run of speech-like frames is a click
MERGE_GAP_SECONDS = 0.3  # a shorter pause stays inside its segment
MIN_SPEECH_SECONDS = 0.15  # a shorter segment is dropped
PAD_SECONDS = 0.1  # kept on each side of a segment, for soft starts and endings
MAX_SEGMENT_SECONDS = 30.0  # a longer segment is cut at its quietest point

_HOP = round(HOP_SECONDS * RATE)
_FRAME = round(FRAME_SECONDS * RATE)
_FFT = 1 << (_FRAME - 1).bit_length()
_BLOCK = 4096  # frames transformed at a time, to bound memory on a long track
_SILENT = 1e-12  # the band power of digital silence is held at this: -120 dBFS


@dataclass(frozen=True)
class Activity:
    """Where the speech is on a track, and how loud the track is over time."""

    spans: list[tuple[float, float]]  # each segment's start and end, in seconds from the start
    envelope: np.ndarray  # the amplitude in the speech band, one value per 10 ms


def features(samples: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The level in dBFS and the spectral flatness of the speech band, for each 10 ms.

    Flatness is the geometric mean of the band's power spectrum over its arithmetic mean: near 0
    for a spectrum with peaks, as voiced speech has, and higher for noise.
    """
    count = -(-samples.size // _HOP)
    lead = (_FRAME - _HOP) // 2  # centre each frame on its 10 ms
    padded = np.concatenate([np.zeros(lead), samples, np.zeros(_FRAME)]).astype(np.float32)
    frames = np.lib.stride_tricks.sliding_window_view(padded, _FRAME)[::_HOP][:count]
    window = np.hanning(_FRAME).astype(np.float32)
    frequency = np.fft.rfftfreq(_FFT, 1 / RATE)
    band = (frequency >= BAND_HZ[0]) & (frequency <= BAND_HZ[1])
    scale = 2.0 / (_FFT * float(np.sum(window**2)))  # band power as a mean square, full scale 1

    level = np.empty(count)
    flatness = np.empty(count)
    for start in range(0, count, _BLOCK):
        block = slice(start, start + _BLOCK)
        power = np.abs(np.fft.rfft(frames[block] * window, _FFT)[:, band]) ** 2 + 1e-30
        level[block] = 10 * np.log10(np.maximum(power.sum(axis=1) * scale, _SILENT))
        flatness[block] = np.exp(np.log(power).mean(axis=1)) / power.mean(axis=1)
    return level, flatness


def detect(samples: np.ndarray) -> Activity:
    """Segment 16 kHz mono ``samples`` into the stretches where someone is speaking.

    The segments are in order, do not overlap, lie inside the track, and are at most
    ``MAX_SEGMENT_SECONDS`` long.
    """
    level, flatness = features(samples)
    if level.size == 0:
        return Activity([], level)
    floor = np.percentile(level, NOISE_PERCENTILE)
    speech = (level >= max(floor + MARGIN_DB, MIN_DBFS)) & (flatness <= MAX_FLATNESS)

    runs = [run for run in _runs(speech) if run[1] - run[0] >= _frames(MIN_RUN_SECONDS)]
    merged: list[list[int]] = []
    for start, stop in runs:
        if merged and start - merged[-1][1] < _frames(MERGE_GAP_SECONDS):
            merged[-1][1] = stop
        else:
            merged.append([start, stop])

    pad = _frames(PAD_SECONDS)
    duration = seconds(samples.size, RATE)
    spans = []
    for start, stop in merged:
        if stop - start < _frames(MIN_SPEECH_SECONDS):
            continue
        for cut_from, cut_to in _cut(max(start - pad, 0), min(stop + pad, level.size), level):
            spans.append(
                (round(cut_from * HOP_SECONDS, 3), min(round(cut_to * HOP_SECONDS, 3), duration))
            )
    return Activity(spans, 10 ** (level / 20))


def _frames(duration: float) -> int:
    return round(duration / HOP_SECONDS)


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """Each run of true values in ``mask``: the index it starts at and the one it stops before."""
    edges = np.flatnonzero(np.diff(mask.astype(np.int8), prepend=0, append=0))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist(), strict=True))


def _cut(start: int, stop: int, level: np.ndarray) -> list[tuple[int, int]]:
    """``start`` to ``stop`` as pieces no longer than the maximum, cut where the track is quietest.

    Each cut falls in the second half of the longest piece allowed, so no piece but the last is
    shorter than half the maximum.
    """
    longest = _frames(MAX_SEGMENT_SECONDS)
    pieces = []
    while stop - start > longest:
        cut = start + longest // 2 + int(np.argmin(level[start + longest // 2 : start + longest]))
        pieces.append((start, cut))
        start = cut
    pieces.append((start, stop))
    return pieces
