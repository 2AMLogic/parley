"""Synthetic tracks with known active intervals, and an upload of the worked example session.

Nothing here is a recording: a "voice" is a buzz of harmonics, written to a temporary directory.
"""

import errno
import json
import os
import signal
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tests.schema.support import REPO, example

SESSION = example("sessions/SE0001.json")
T1, T2 = (track["id"] for track in SESSION["tracks"])
# What is spoken on each fixture track. It is stated here, never taken from a speaker's
# first language: that does not say what they spoke in this session.
LANGUAGES = {T1: "en", T2: "es"}
RATES = {track["id"]: track["sample_rate"] for track in SESSION["tracks"]}
SECONDS = {track["id"]: track["duration"] for track in SESSION["tracks"]}
# The intervals in which each speaker of the example "talks", in seconds from the start of
# their own track. They take turns.
ACTIVE = {T1: [(0.4, 2.0), (4.6, 5.6)], T2: [(2.5, 4.25)]}
# How far a detected boundary may sit from the generated one: the padding the detector adds
# around speech (0.1 s) and room for its 25 ms analysis frames.
TOLERANCE = 0.15


def voice(seconds, rate, intervals, *, pitch=120.0, level=0.1, noise=0.0003, seed=0):
    """A stand-in for speech: harmonics of ``pitch`` inside ``intervals``, faint noise throughout.

    ``level`` is the RMS of the buzz and ``noise`` the RMS of the noise, both with full scale 1.
    """
    time = np.arange(round(seconds * rate)) / rate
    rng = np.random.default_rng(seed)
    buzz = np.zeros(time.size)
    for harmonic in range(1, int(3600 // pitch) + 1):
        phase = rng.uniform(0, 2 * np.pi)
        buzz += np.sin(2 * np.pi * harmonic * pitch * time + phase) / harmonic
    buzz *= level / np.sqrt(np.mean(buzz**2))
    buzz *= 1 - 0.3 * (1 + np.cos(2 * np.pi * 4 * time)) / 2  # a syllable-like rise and fall
    return buzz * gate(time, intervals) + rng.normal(0, noise, time.size)


def gate(time, intervals, ramp=0.01):
    """1 inside each interval and 0 outside, with a short ramp at each edge."""
    opened = np.zeros(time.size)
    for start, end in intervals:
        rise = np.clip((time - start) / ramp, 0, 1)
        fall = np.clip((end - time) / ramp, 0, 1)
        opened = np.maximum(opened, np.minimum(rise, fall))
    return opened


def example_tracks():
    """The two tracks of the example session, as samples and rate, active in ``ACTIVE``."""
    return {
        T1: (voice(SECONDS[T1], RATES[T1], ACTIVE[T1], pitch=120.0, seed=1), RATES[T1]),
        T2: (voice(SECONDS[T2], RATES[T2], ACTIVE[T2], pitch=210.0, seed=2), RATES[T2]),
    }


def upload(directory, tracks=None, *, offsets=None, change=None):
    """Write the example session's upload into ``directory`` and return its metadata file.

    ``tracks`` maps a track id to ``(samples, rate)``; a track left out is the clean example
    track. ``change`` is called with the metadata before it is written.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    audio = {**example_tracks(), **(tracks or {})}
    metadata = {"session": SESSION["id"], "licence": SESSION["licence"], "tracks": []}
    for track in SESSION["tracks"]:
        name = Path(track["audio"]).name
        samples, rate = audio[track["id"]]
        sf.write(directory / name, samples, rate, subtype="PCM_16")
        entry = {
            "id": track["id"],
            "speaker": track["speaker"],
            "language": LANGUAGES[track["id"]],
            "audio": name,
        }
        if offsets:
            entry["offset"] = offsets[track["id"]]
        metadata["tracks"].append(entry)
    if change:
        change(metadata)
    path = directory / "upload.json"
    path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return path


def no_hard_links(monkeypatch):
    """Make every hard link fail the way a file system that has none refuses one.

    Returns the refusal, for a test that wraps it.
    """

    def refuse(source, destination, **_):
        raise OSError(errno.EOPNOTSUPP, os.strerror(errno.EOPNOTSUPP), source, None, destination)

    monkeypatch.setattr(os, "link", refuse)
    return refuse


def open_files_stay(monkeypatch):
    """Refuse to remove a file while this process has it open, the way Windows refuses.

    It knows the descriptors ``os.open`` returned, which is how ingest opens its lock files,
    and it refuses ``Path.unlink``, which is how ingest removes a file.
    """
    descriptors = set()
    open_, close, unlink = os.open, os.close, Path.unlink

    def opening(*args, **kwargs):
        descriptor = open_(*args, **kwargs)
        descriptors.add(descriptor)
        return descriptor

    def closing(descriptor):
        descriptors.discard(descriptor)
        close(descriptor)

    def is_open(path):
        for descriptor in tuple(descriptors):
            try:
                if os.path.samestat(os.fstat(descriptor), os.stat(path)):
                    return True
            except OSError:  # the file is gone, or the descriptor was closed some other way
                continue
        return False

    def removing(path, missing_ok=False):
        if is_open(path):
            raise PermissionError(errno.EACCES, "the file is open in a process", str(path))
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(os, "open", opening)
    monkeypatch.setattr(os, "close", closing)
    monkeypatch.setattr(Path, "unlink", removing)


def killed(script, *arguments, how):
    """Run ``script`` in another Python process and end it with ``how`` once it prints a line.

    The script prints its line at the point the test wants the process to die at.
    """
    if os.name != "posix" or not hasattr(signal, how):
        pytest.skip(f"requires POSIX {how} termination")
    signum = getattr(signal, how)
    process = subprocess.Popen(
        [sys.executable, "-c", script, *map(str, arguments)],
        cwd=REPO,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout.readline() != "", "the process ended before it got that far"
        process.send_signal(signum)
        assert process.wait(30) == -signum
    finally:
        if process.poll() is None:
            process.send_signal(getattr(signal, "SIGKILL", signal.SIGTERM))
            process.wait(30)
        process.stdout.close()


@contextmanager
def umask(mask):
    """Create files under ``mask`` inside the block, then put the earlier umask back."""
    earlier = os.umask(mask)
    try:
        yield
    finally:
        os.umask(earlier)


def permissions(path):
    return stat.S_IMODE(Path(path).stat().st_mode)


def spans(result, track):
    """The ``(start, end)`` of each segment the result holds for ``track``, in order."""
    return [(s["start"], s["end"]) for s in result["segments"] if s["track"] == track]


def flags(result, track):
    return result["qc"]["tracks"][track]["flags"]
