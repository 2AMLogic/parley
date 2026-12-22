"""Read and rewrite a track's samples: silence a span, or cut one out.

Needs ``soundfile`` and ``numpy`` from the ``screening`` dependency group. Every span is in seconds
from the start of the track it belongs to: the two tracks of a session do not share a clock.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from fractions import Fraction
from pathlib import Path

import numpy as np
import soundfile as sf

from screening.state import MASKED, Partner, SessionState

Span = tuple[float, float]
Spans = tuple[list[Span], list[Span]]
NEAR = 1e-6


class AudioError(ValueError):
    """A track's audio cannot be read or written. The message names the file."""


# The sample type each uncompressed subtype is read as, so that reading and writing it back loses
# nothing. A compressed subtype is not a Parley track. The 8-bit encodings, signed in FLAC and
# unsigned in WAV, are read into the high byte of a 16-bit sample and written back from it, so
# zero is silence in both: the middle value, 128, of an unsigned sample.
DTYPES = {
    "PCM_S8": "int16",
    "PCM_U8": "int16",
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


def _selected(record: dict, state: SessionState) -> Iterator[tuple[str, str, Span, Partner | None]]:
    """``(key, track, interval, partner)`` of every span a mask or a drop takes out of the audio.

    The key is the segment id for a decision on a segment of the record, and the id of the held
    decision for one a reviewer settled as a mask.
    """
    for segment in record["segments"]:
        if state.decision(segment["id"]):
            own = (segment["start"], segment["end"])
            yield segment["id"], segment["track"], own, state.partners.get(segment["id"])
    for hold in state.holds:
        if hold.disposition == MASKED and hold.place:
            yield hold.id, hold.place.track, (hold.place.start, hold.place.end), hold.partner


def interval_problems(originals: Path, record: dict, state: SessionState) -> dict[str, str]:
    """Check each selected interval against the frames actually available on its own track.

    The problems are keyed by segment id, or by the id of a held decision.
    """
    lengths = {}
    problems = {}
    tracks = {track["id"] for track in record["tracks"]}
    for key, own_track, own, partner in _selected(record, state):
        if own_track not in tracks:
            problems[key] = f"{own_track} is not a track of the session"
            continue
        other = partner.span(*own) if partner else None
        for track in record["tracks"]:
            span = own if track["id"] == own_track else other
            if span is None:
                continue
            path = originals / track["audio"]
            try:
                if path not in lengths:
                    info = sf.info(str(path))
                    lengths[path] = (info.frames, info.samplerate)
            except sf.LibsndfileError as error:
                problems[key] = f"{path}: {error}"
                break
            frames, rate = lengths[path]
            start, end = span
            if 0 <= start < end and end * rate <= frames + NEAR:
                first, last = sample_span(start, end, rate)
                if first < last <= frames:
                    continue
            problems[key] = (
                f"{track['audio']}: interval {start}–{end} is outside the recorded audio "
                "or covers no samples"
            )
            break
    return problems


def _cut_spans(cuts: Sequence[Span], sample_rate: int, length: int) -> list[tuple[int, int]]:
    """The sample spans the cuts remove, in order, with any that touch or overlap made one."""
    spans: list[tuple[int, int]] = []
    for a, b in sorted(
        (min(a, length), min(b, length))
        for a, b in (sample_span(s, e, sample_rate) for s, e in cuts)
    ):
        if b <= a:
            continue
        if spans and a <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], b))
        else:
            spans.append((a, b))
    return spans


def _silenced(
    chunk: np.ndarray, silences: Sequence[Span], sample_rate: int, base: int, silence: int
) -> np.ndarray:
    chunk = chunk.copy()
    for start, end in silences:
        a, b = sample_span(start, end, sample_rate)
        a, b = max(a - base, 0), max(b - base, 0)
        if b > a:
            chunk[a : min(b, len(chunk))] = silence
    return chunk


def cut_samples(cuts: Sequence[Span], sample_rate: int, length: int) -> list[tuple[int, int]]:
    """The sample spans ``cuts`` remove from a track of ``length`` samples, in order."""
    return _cut_spans(cuts, sample_rate, length)


def moved(
    seconds: float, cut_spans: Sequence[tuple[int, int]], sample_rate: int, length: int
) -> float:
    """Where the time ``seconds`` falls once ``cut_spans`` are out of a track of ``length`` samples.

    The time is carried to its place among the samples that remain, then written in whole
    milliseconds, rounded down so that it never points past the audio. A time inside a cut lands
    on the cut, and one past the last whole sample lands on it. The same rule serves a start, an
    end and a duration, so a boundary two segments share stays one time and no later time comes
    out earlier than one before it. The arithmetic is exact, so a rate with a fraction of a sample
    to the millisecond rounds the same way.
    """
    position = min(Fraction(str(seconds)) * sample_rate, length)
    kept = position - sum(max(min(position, b) - a, 0) for a, b in cut_spans)
    return math.floor(kept * 1000 / sample_rate) / 1000


def render(
    data: np.ndarray,
    sample_rate: int,
    cuts: Sequence[Span],
    silences: Sequence[Span],
    *,
    silence: int = 0,
) -> np.ndarray:
    """Remove cuts and fill silenced spans with the encoding's decoded silence, in original time.

    The audio between the spans is kept sample for sample.
    """
    pieces = []
    position = 0
    for a, b in _cut_spans(cuts, sample_rate, len(data)):
        pieces.append(_silenced(data[position:a], silences, sample_rate, position, silence))
        position = b
    pieces.append(_silenced(data[position:], silences, sample_rate, position, silence))
    return np.concatenate(pieces)
