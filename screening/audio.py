"""Read and rewrite a track's samples: silence a span, or cut one out.

Needs ``soundfile`` and ``numpy`` from the ``screening`` dependency group. Every span is in seconds
from the start of the track it belongs to: the two tracks of a session do not share a clock.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import soundfile as sf

from screening.state import DROPPED, MASKED, SessionState

Span = tuple[float, float]
Spans = tuple[list[Span], list[Span]]
NEAR = 1e-6


class AudioError(ValueError):
    """A track's audio cannot be read or written. The message names the file."""


# The sample type each uncompressed subtype is read as, so that reading and writing it back loses
# nothing. A compressed subtype is not a Parley track.
DTYPES = {
    "PCM_16": "int16",
    "PCM_24": "int32",
    "PCM_32": "int32",
    "FLOAT": "float32",
    "DOUBLE": "float64",
    "ALAW": "int16",
    "ULAW": "int16",
}


def read(path: Path) -> tuple[np.ndarray, int, str]:
    """The mono samples in ``path`` as they were recorded, with the sample rate and the subtype."""
    try:
        with sf.SoundFile(str(path)) as handle:
            if handle.channels != 1:
                raise AudioError(f"{path}: {handle.channels} channels; a track is mono")
            if handle.subtype not in DTYPES:
                raise AudioError(f"{path}: {handle.subtype} is not uncompressed samples")
            return handle.read(dtype=DTYPES[handle.subtype]), handle.samplerate, handle.subtype
    except sf.LibsndfileError as error:
        raise AudioError(f"{path}: {error}") from error


def write(path: Path, samples: np.ndarray, sample_rate: int, subtype: str) -> Path:
    """Write ``samples`` to ``path`` in the format its name asks for, creating its directory."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(
        str(path),
        samples,
        sample_rate,
        format="FLAC" if path.suffix == ".flac" else "WAV",
        subtype=subtype,
    )
    return path


def sample(seconds: float, sample_rate: int, up: bool = False) -> int:
    """The sample ``seconds`` falls on. A span ends on the sample after its last one with ``up``."""
    exact = seconds * sample_rate
    nearest = round(exact)
    if abs(exact - nearest) < NEAR:
        return nearest
    return math.ceil(exact) if up else math.floor(exact)


def sample_span(start: float, end: float, sample_rate: int) -> tuple[int, int]:
    """``[start, end)`` in samples, rounded outward so the whole span is covered."""
    return sample(start, sample_rate), sample(end, sample_rate, up=True)


def interval_problems(originals: Path, record: dict, state: SessionState) -> dict[str, str]:
    """Check each selected interval against the frames actually available on its own track."""
    selected = {f.segment for f in state.flags if f.disposition in (MASKED, DROPPED)}
    lengths = {}
    problems = {}
    for segment in record["segments"]:
        sid = segment["id"]
        if sid not in selected:
            continue
        own = (segment["start"], segment["end"])
        partner = state.partners.get(sid)
        other = partner.span(*own) if partner else None
        for track in record["tracks"]:
            span = own if track["id"] == segment["track"] else other
            if span is None:
                continue
            path = originals / track["audio"]
            try:
                if path not in lengths:
                    info = sf.info(str(path))
                    lengths[path] = (info.frames, info.samplerate)
            except sf.LibsndfileError as error:
                problems[sid] = f"{path}: {error}"
                break
            frames, rate = lengths[path]
            start, end = span
            if 0 <= start < end and end * rate <= frames + NEAR:
                first, last = sample_span(start, end, rate)
                if first < last <= frames:
                    continue
            problems[sid] = (
                f"{track['audio']}: interval {start}–{end} is outside the recorded audio "
                "or covers no samples"
            )
            break
    return problems


def _cut_spans(cuts: Sequence[Span], sample_rate: int, length: int) -> list[tuple[int, int]]:
    spans = sorted(
        (min(a, length), min(b, length))
        for a, b in (sample_span(s, e, sample_rate) for s, e in cuts)
    )
    return [(a, b) for a, b in spans if b > a]


def _silenced(
    chunk: np.ndarray, silences: Sequence[Span], sample_rate: int, base: int
) -> np.ndarray:
    chunk = chunk.copy()
    for start, end in silences:
        a, b = sample_span(start, end, sample_rate)
        a, b = max(a - base, 0), max(b - base, 0)
        if b > a:
            chunk[a : min(b, len(chunk))] = 0
    return chunk


def cut_samples(cuts: Sequence[Span], sample_rate: int, length: int) -> list[tuple[int, int]]:
    """The sample spans ``cuts`` remove from a track of ``length`` samples, in order."""
    return _cut_spans(cuts, sample_rate, length)


def removed_before(cut_spans: Sequence[tuple[int, int]], position: int) -> int:
    """How many samples the cuts that end at or before ``position`` remove."""
    return sum(b - a for a, b in cut_spans if b <= position)


def render(
    data: np.ndarray, sample_rate: int, cuts: Sequence[Span], silences: Sequence[Span]
) -> np.ndarray:
    """``data`` with every cut taken out and every silence set to zero, both given in original time.

    The audio between the spans is kept sample for sample.
    """
    pieces = []
    position = 0
    for a, b in _cut_spans(cuts, sample_rate, len(data)):
        pieces.append(_silenced(data[position:a], silences, sample_rate, position))
        position = b
    pieces.append(_silenced(data[position:], silences, sample_rate, position))
    return np.concatenate(pieces)
