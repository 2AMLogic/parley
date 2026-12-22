"""Read an uploaded track, keep it as it was uploaded, and write its mono 16 kHz FLAC copy."""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from math import gcd
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

RATE = 16000  # samples per second of every normalised copy
CODEC = "flac"
SUBTYPE = "PCM_16"


class AudioError(Exception):
    """A track could not be read or stored. The message names the file and says why."""


@dataclass(frozen=True)
class Decoded:
    """An upload as it was recorded: ``samples`` is frames by channels, with full scale 1."""

    samples: np.ndarray
    rate: int


def probe(path: Path) -> str:
    """The container format of ``path``, such as ``wav``. Raises unless it is decodable audio."""
    try:
        info = sf.info(path)
    except (sf.LibsndfileError, OSError) as error:
        raise AudioError(f"{path}: cannot be decoded: {error}") from error
    if info.frames == 0:
        raise AudioError(f"{path}: holds no audio")
    return info.format.lower()


def decode(path: Path) -> Decoded:
    """Every channel of ``path`` at the rate it was uploaded with, before any conversion."""
    probe(path)
    try:
        samples, rate = sf.read(path, dtype="float32", always_2d=True)
    except (sf.LibsndfileError, OSError) as error:
        raise AudioError(f"{path}: cannot be decoded: {error}") from error
    if not np.isfinite(samples).all():
        raise AudioError(f"{path}: holds samples that are not finite numbers")
    return Decoded(samples, rate)


def seconds(frames: int, rate: int) -> float:
    """The length of ``frames`` samples, in whole milliseconds so no time points past the audio."""
    return (frames * 1000 // rate) / 1000


def downmix(samples: np.ndarray) -> np.ndarray:
    """One channel from frames by channels: the mean of the channels."""
    return samples.mean(axis=1)


def resample(mono: np.ndarray, rate: int) -> np.ndarray:
    """``mono`` at 16 kHz. The level is left alone.

    Going down in rate, everything above 8 kHz is filtered out first so it cannot fold back.
    """
    if rate == RATE:
        return mono
    shared = gcd(RATE, rate)
    return resample_poly(mono, RATE // shared, rate // shared)


def write_flac(path: Path, samples: np.ndarray) -> None:
    """Write 16 kHz mono ``samples`` as 16-bit FLAC. A sample beyond full scale is held at it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(np.rint(samples * 32768.0), -32768, 32767).astype(np.int16)
    sf.write(path, pcm, RATE, format="FLAC", subtype=SUBTYPE)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check_original(source: Path, destination: Path) -> None:
    """Raise unless ``destination`` is free or already holds ``source`` byte for byte.

    Call it for every track of a session before ``store_original`` for any of them: a
    stored original that differs then stops the run before anything of the session is written.
    """
    if destination.exists() and sha256(destination) != sha256(source):
        raise AudioError(f"{destination}: already holds a different original than {source}")


def store_original(source: Path, destination: Path) -> str:
    """Copy ``source`` to ``destination`` byte for byte and return its SHA-256.

    An original already stored there is left alone: the same bytes are accepted, and
    different bytes are an error, so a second upload never silently replaces the first.
    """
    digest = sha256(source)
    check_original(source, destination)
    if destination.exists():
        return digest
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    if sha256(destination) != digest:
        raise AudioError(f"{destination}: the stored copy differs from {source}")
    return digest
