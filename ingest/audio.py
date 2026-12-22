"""Read an uploaded track, keep it as it was uploaded, and write its mono 16 kHz FLAC copy."""

from __future__ import annotations

import ctypes
import errno
import glob
import hashlib
import os
import shutil
import sys
import uuid
from dataclasses import dataclass
from math import gcd
from pathlib import Path

import numpy as np
import soundfile as sf
from filelock import SoftFileLock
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


def check_original(source: Path, destination: Path, digest: str | None = None) -> bool:
    """Return whether the original exists. Raise if its container or digest differs.

    A track keeps one original, whatever its container: one stored beside ``destination``
    under another extension is a different original, as one with other bytes is.

    Call it for every track of a session before ``store_original`` for any of them: a
    stored original that differs then stops the run before anything of the session is written.
    """
    for original in destination.parent.glob(f"{glob.escape(destination.stem)}.*"):
        if original != destination:
            raise AudioError(f"{original}: already holds a different original than {source}")
    if not destination.exists():
        return False
    expected = sha256(source) if digest is None else digest
    if sha256(destination) != expected:
        raise AudioError(f"{destination}: already holds a different original than {source}")
    return True


_NEW_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL  # fails where a file already is


def _rename_noreplace(copy: Path, destination: Path) -> None:
    """Atomically rename a staged original only if the destination is still free."""
    if os.name == "nt":
        os.rename(copy, destination)  # Windows rename refuses an existing destination.
        return

    # Python's POSIX rename replaces a file. Request the native exclusive variant.
    if sys.platform == "darwin":
        name, at_fdcwd, no_replace = "renameatx_np", -2, 0x4  # RENAME_EXCL
    else:
        name, at_fdcwd, no_replace = "renameat2", -100, 1  # RENAME_NOREPLACE
    rename = getattr(ctypes.CDLL(None, use_errno=True), name, None)
    if rename is None:
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS), destination)
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(at_fdcwd, os.fsencode(copy), at_fdcwd, os.fsencode(destination), no_replace) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), destination)


def _put_in_place(copy: Path, destination: Path) -> None:
    """Publish a complete original in one step. The caller verifies the winning file."""
    try:
        os.link(copy, destination)
        return
    except FileExistsError:
        return
    except OSError:
        pass  # Try an exclusive rename when a hard link cannot be made.

    try:
        _rename_noreplace(copy, destination)
    except FileExistsError:
        return
    except OSError as error:
        if error.errno in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
            raise AudioError(
                f"{destination}: the store needs hard links or an atomic rename "
                "that preserves an existing file"
            ) from error
        raise


def store_original(source: Path, destination: Path) -> str:
    """Copy ``source`` to ``destination`` byte for byte and return its SHA-256.

    An original already stored for the track is left alone: the same bytes are accepted, and
    different bytes are an error, so a second upload never silently replaces the first.

    The copy is made beside ``destination`` and put in place whole, and only where nothing
    is: of two runs that store at once, one stores and the other is held to what it stored.
    It is created as any file of the store is, so the original has the permissions the
    umask of the run gives a new file. The digest is returned only once the file at
    ``destination`` has been read back and is ``source``.
    """
    digest = sha256(source)
    if check_original(source, destination, digest):
        return digest

    destination.parent.mkdir(parents=True, exist_ok=True)
    # Not ``tempfile.mkstemp``: its file is for its owner alone, and this file is the one kept.
    copy = destination.parent / f".{uuid.uuid4().hex}.part"
    os.close(os.open(copy, _NEW_FILE, 0o666))
    try:
        shutil.copyfile(source, copy)
        if sha256(copy) != digest:
            raise AudioError(f"{destination}: the stored copy differs from {source}")
        # Standalone writers of original.wav and original.flac share this lock too.
        with SoftFileLock(destination.parent / f".{destination.stem}.lock"):
            if check_original(source, destination, digest):
                return digest
            _put_in_place(copy, destination)
            if sha256(destination) != digest:
                raise AudioError(f"{destination}: already holds a different original than {source}")
    finally:
        copy.unlink(missing_ok=True)
    return digest
