"""Read an uploaded track, keep it as it was uploaded, and write its mono 16 kHz FLAC copy."""

from __future__ import annotations

import ctypes
import errno
import glob
import hashlib
import os
import shutil
import sys
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from math import gcd
from pathlib import Path

import numpy as np
import soundfile as sf
from filelock import lock_descriptor
from scipy.signal import resample_poly

RATE = 16000  # samples per second of every normalised copy
CODEC = "flac"
SUBTYPE = "PCM_16"
LOCK_WAIT = 60.0  # seconds a run waits for a lock another run holds, before it gives up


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


_NO_LOCKS = (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOLCK)


def _is_at(path: Path, descriptor: int) -> bool:
    """Whether the open file ``descriptor`` is the file that ``path`` names now."""
    try:
        return os.path.samestat(os.fstat(descriptor), os.stat(path))
    except FileNotFoundError:
        return False


def _take(path: Path) -> int | None:
    """Lock the file at ``path`` and return it open, or return None while another run holds it."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    held = False
    try:
        # A holder removes the file as it lets go. A lock on a file that has lost its name
        # keeps no one out, since the next run makes a new file there: that is not the lock.
        held = lock_descriptor(descriptor, blocking=False) and _is_at(path, descriptor)
    except OSError as error:
        if error.errno in _NO_LOCKS:
            raise AudioError(f"{path}: the store needs file locks: {error.strerror}") from error
        raise
    finally:
        if not held:
            os.close(descriptor)
    return descriptor if held else None


def _let_go(path: Path, descriptor: int) -> None:
    """Remove the lock file ``path`` and close ``descriptor``, which ends the lock held on it.

    The file goes while the lock is still held, so that it cannot be a later holder's file.
    A store that keeps a file for as long as it is open, as Windows does, refuses that. There
    the file is closed first and removed by name after. Such a store refuses this too while
    another run has the file open, which a run does from before it takes the lock until it
    lets go, so the file of a run that holds the lock by then stays where it is.
    """
    refused = False
    try:
        if _is_at(path, descriptor):
            try:
                path.unlink()
            except PermissionError:
                refused = True
    except OSError:
        pass  # a file that cannot be removed stays, and holds nothing
    finally:
        os.close(descriptor)
    if refused:
        # Still refused: another run has the file open, to take the lock or to see that it
        # is held. The file is that run's to remove if it takes the lock, and holds nothing
        # if it does not.
        with suppress(OSError):
            path.unlink()


@contextmanager
def exclusive(path: Path, wait: float | None = None) -> Iterator[None]:
    """Hold the lock file ``path`` for the block, so that one run at a time is inside it.

    The lock is the operating system's lock on the open file, not the presence of the file. It
    ends with the process that holds it, however that process ends, so a run that was killed
    holds nothing: the file it left is taken like a new one. A holder removes the file as it
    lets go, without removing the file of the run that holds the lock next.

    A run waits ``wait`` seconds for its turn, ``LOCK_WAIT`` unless given, and then raises
    rather than wait on.
    """
    wait = LOCK_WAIT if wait is None else wait
    give_up = time.monotonic() + wait
    while (descriptor := _take(path)) is None:
        if time.monotonic() >= give_up:
            raise AudioError(
                f"{path}: another ingest still holds this lock after {wait:g} s; "
                "run this one again when that one has finished"
            )
        time.sleep(0.05)
    try:
        yield
    finally:
        _let_go(path, descriptor)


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


@contextmanager
def _staged_copy(source: Path, destination: Path, digest: str) -> Iterator[Path]:
    """Yield a verified copy beside the destination, with the store's usual permissions."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Not ``tempfile.mkstemp``: its file is for its owner alone, and this file is the one kept.
    copy = destination.parent / f".{uuid.uuid4().hex}.part"
    os.close(os.open(copy, _NEW_FILE, 0o666))
    try:
        shutil.copyfile(source, copy)
        if sha256(copy) != digest:
            raise AudioError(f"{destination}: the stored copy differs from {source}")
        yield copy
    finally:
        copy.unlink(missing_ok=True)


def store_originals(files: Sequence[tuple[Path, Path]]) -> list[str]:
    """Store (source, destination) pairs for distinct tracks and return digests in input order.

    Existing originals are immutable. For each missing one, hold its publication lock from
    the final conflict check until all originals have been published. A conflict or a lock
    timeout on any track therefore refuses the whole pair before publishing either track.
    """
    digests = []
    missing = []
    for source, destination in files:
        digest = sha256(source)
        digests.append(digest)
        if not check_original(source, destination, digest):
            missing.append((destination, source, digest))

    with ExitStack() as stack:
        ready = []
        for destination, source, digest in sorted(missing):  # consistent track lock order
            copy = stack.enter_context(_staged_copy(source, destination, digest))
            stack.enter_context(exclusive(destination.parent / f".{destination.stem}.lock"))
            if not check_original(source, destination, digest):
                ready.append((copy, destination, source, digest))

        for copy, destination, source, digest in ready:
            _put_in_place(copy, destination)
            if sha256(destination) != digest:
                raise AudioError(f"{destination}: already holds a different original than {source}")
    return digests


def store_original(source: Path, destination: Path) -> str:
    """Store or reuse one byte-identical original and return its verified SHA-256."""
    return store_originals([(source, destination)])[0]
