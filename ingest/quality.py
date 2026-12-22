"""The quality checks on an uploaded track. A check flags a track for a reviewer; none drops it.

Clipping, level and sample rate are measured on the upload as it was decoded, before the 16 kHz
copy is made: resampling smears a clipped run, and the copy hides a low sample rate.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from itertools import chain

import numpy as np

from ingest.vad import HOP_SECONDS

MIN_SAMPLE_RATE = 16000  # the dataset format's minimum; a higher rate such as 48 kHz is valid
CLIP_LEVEL = 0.999  # a sample at or beyond this share of full scale is a full-scale sample
CLIP_RUN_SAMPLES = 3  # this many of them in a row is a clipped run; a lone peak is not
CLIP_MIN_RUNS = 5  # a track with this many clipped runs is flagged
LONG_SILENCE_SECONDS = 30.0  # a longer stretch with no detected speech is flagged
LOW_LEVEL_DBFS = -40.0  # speech whose RMS level is below this is flagged
SECOND_VOICE_CORRELATION = 0.5  # the envelopes of the two tracks match at least this closely
SECOND_VOICE_MAX_LAG_SECONDS = 0.5  # the longest delay searched for the partner's voice
ALIGNMENT_TOLERANCE_SECONDS = 0.05  # a smaller delay does not say which microphone was second

SILENT_DBFS = -120.0  # the level reported for digital silence
FLAGS = ("clipping", "long-silence", "low-level", "low-sample-rate", "second-voice")

_SMOOTH_FRAMES = 5  # envelopes are averaged over 50 ms, so a little jitter does not matter
_MIN_OVERLAP_SECONDS = 1.0  # two tracks that share less time than this are not compared


def thresholds() -> dict[str, float]:
    """The thresholds in force, as the ingest result records them."""
    return {
        "min_sample_rate": MIN_SAMPLE_RATE,
        "clip_level": CLIP_LEVEL,
        "clip_run_samples": CLIP_RUN_SAMPLES,
        "clip_min_runs": CLIP_MIN_RUNS,
        "long_silence_seconds": LONG_SILENCE_SECONDS,
        "low_level_dbfs": LOW_LEVEL_DBFS,
        "second_voice_correlation": SECOND_VOICE_CORRELATION,
        "second_voice_max_lag_seconds": SECOND_VOICE_MAX_LAG_SECONDS,
        "alignment_tolerance_seconds": ALIGNMENT_TOLERANCE_SECONDS,
    }


def clipped_runs(samples: np.ndarray) -> int:
    """How many runs of full-scale samples the upload has. ``samples`` is frames by channels."""
    full = (np.abs(samples) >= CLIP_LEVEL).any(axis=1)
    edges = np.flatnonzero(np.diff(full.astype(np.int8), prepend=0, append=0))
    return int(np.count_nonzero(edges[1::2] - edges[::2] >= CLIP_RUN_SAMPLES))


def longest_silence(spans: Sequence[tuple[float, float]], duration: float) -> float:
    """The longest stretch of the track with no segment, counting its start and its end."""
    edges = [0.0, *chain.from_iterable(spans), duration]
    gaps = zip(edges[::2], edges[1::2], strict=True)
    return round(max(after - before for before, after in gaps), 3)


def level_dbfs(mono: np.ndarray, rate: int, spans: Sequence[tuple[float, float]]) -> float:
    """The RMS level of the speech in ``spans``, in dB below full scale.

    With no speech to measure it is the level of the whole track.
    """
    parts = [mono[int(start * rate) : int(end * rate)] for start, end in spans] or [mono]
    power = sum(float(np.sum(np.square(part, dtype=np.float64))) for part in parts)
    size = sum(part.size for part in parts)
    if not size or not power:
        return SILENT_DBFS
    return round(max(10 * math.log10(power / size), SILENT_DBFS), 1)


def partner_match(own: np.ndarray, partner: np.ndarray, lead: int) -> tuple[float, float]:
    """How closely one track's loudness follows its partner's, and how much later.

    ``own`` and ``partner`` are envelopes with one value per 10 ms, and ``own`` started ``lead``
    values after ``partner`` on the session clock. Returns the highest correlation between the
    two over the delays a call can produce, and the delay in seconds it was found at: positive
    when ``own`` has the shared sound later, so its microphone heard the voice second.
    """
    kernel = np.full(_SMOOTH_FRAMES, 1 / _SMOOTH_FRAMES)
    own, partner = np.convolve(own, kernel, "same"), np.convolve(partner, kernel, "same")
    reach = round(SECOND_VOICE_MAX_LAG_SECONDS / HOP_SECONDS)
    best = None
    for lag in range(-reach, reach + 1):
        shift = lead - lag  # own[i] is compared with partner[i + shift]
        start, stop = max(0, -shift), min(own.size, partner.size - shift)
        if stop - start < _MIN_OVERLAP_SECONDS / HOP_SECONDS:
            continue
        ours = own[start:stop] - own[start:stop].mean()
        theirs = (
            partner[start + shift : stop + shift] - partner[start + shift : stop + shift].mean()
        )
        scale = math.sqrt(float(np.sum(ours * ours)) * float(np.sum(theirs * theirs)))
        correlation = float(np.sum(ours * theirs)) / scale if scale else 0.0
        if best is None or correlation > best[0]:
            best = (correlation, lag * HOP_SECONDS)
    return (round(best[0], 3), round(best[1], 3)) if best else (0.0, 0.0)


def flags(measurements: Mapping[str, float]) -> list[str]:
    """The checks a track with these measurements fails, in the order of ``FLAGS``."""
    failed = {
        "clipping": measurements["clipped_runs"] >= CLIP_MIN_RUNS,
        "long-silence": measurements["longest_silence"] > LONG_SILENCE_SECONDS
        or measurements["speech_seconds"] == 0,
        "low-level": measurements["speech_level_dbfs"] < LOW_LEVEL_DBFS,
        "low-sample-rate": measurements["sample_rate"] < MIN_SAMPLE_RATE,
        "second-voice": measurements["partner_correlation"] >= SECOND_VOICE_CORRELATION
        and measurements["partner_lag"] >= -ALIGNMENT_TOLERANCE_SECONDS,
    }
    return [flag for flag in FLAGS if failed[flag]]
