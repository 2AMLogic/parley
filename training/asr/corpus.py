"""Utterance lists: what a corpus script writes and what every other command reads.

A list is a JSON Lines file with one object per utterance: its id, the path of its audio relative
to the data root, the transcript as the source wrote it, its length in seconds and its speaker.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

import numpy as np
import soundfile as sf

SAMPLE_RATE = 16000


@dataclass(frozen=True)
class Utterance:
    """One recorded utterance and its transcript."""

    id: str
    audio: str
    text: str
    seconds: float
    speaker: str

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("an utterance needs an id")

    @classmethod
    def from_dict(cls, data: Mapping) -> Utterance:
        fields = cls.__dataclass_fields__
        missing = sorted(set(fields) - set(data))
        unknown = sorted(set(data) - set(fields))
        if missing:
            raise ValueError(f"an utterance lacks the field {missing[0]!r}")
        if unknown:
            raise ValueError(f"an utterance carries the unknown field {unknown[0]!r}")
        values = {name: data[name] for name in fields}
        for name in ("id", "audio", "text", "speaker"):
            if not isinstance(values[name], str):
                raise ValueError(f"the field {name!r} must be text")
        if isinstance(values["seconds"], bool) or not isinstance(values["seconds"], (int, float)):
            raise ValueError("the field 'seconds' must be a number")
        utterance = cls(**values)
        if not utterance.id:
            raise ValueError("an utterance needs an id")
        _check_relative(utterance.audio)
        return utterance

    def to_dict(self) -> dict:
        return asdict(self)


def read_list(path: Path) -> list[Utterance]:
    """Every utterance of the list at ``path``, in file order."""
    rows = []
    # A record ends only at a newline. str.splitlines would also break it at a U+2028, U+2029
    # or U+0085, which write_list leaves unescaped inside a transcript.
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            if line.strip():
                try:
                    rows.append(Utterance.from_dict(json.loads(line)))
                except ValueError as error:
                    raise ValueError(f"{path}: line {number}: {error}") from error
    return rows


@contextmanager
def atomic_output(path: Path) -> Iterator[Path]:
    """Replace a corpus file only after its writer has finished and closed it."""
    with TemporaryDirectory(dir=path.parent, prefix=".write-") as staging:
        temporary = Path(staging) / "output"
        yield temporary
        temporary.replace(path)


def write_list(path: Path, utterances: Iterable[Utterance]) -> None:
    """Write ``utterances`` to ``path`` as JSON Lines, refusing a repeated id."""
    path.parent.mkdir(parents=True, exist_ok=True)
    seen = set()
    rows = list(utterances)
    for utterance in rows:
        _check_relative(utterance.audio)
        if utterance.id in seen:
            raise ValueError(f"{path}: repeated id {utterance.id!r}")
        seen.add(utterance.id)
    with atomic_output(path) as temporary, temporary.open("w", encoding="utf-8") as handle:
        for utterance in rows:
            handle.write(json.dumps(utterance.to_dict(), ensure_ascii=False) + "\n")


def _check_relative(audio: str) -> None:
    path = PurePosixPath(audio)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"audio path {audio!r} must be relative to the data root")


def resolve(root: Path, utterance: Utterance) -> Path:
    """The audio file of ``utterance`` under the data root ``root``."""
    return root / utterance.audio


def list_stats(utterances: Iterable[Utterance]) -> dict:
    """How many utterances, hours of audio and speakers a list holds."""
    rows = list(utterances)
    return {
        "utterances": len(rows),
        "hours": round(sum(row.seconds for row in rows) / 3600, 4),
        "speakers": len({row.speaker for row in rows}),
    }


def speaker_overlap(lists: Mapping[str, Iterable[Utterance]]) -> dict[str, int]:
    """For each pair of lists, in the order given, how many speakers appear in both."""
    speakers = {name: {row.speaker for row in rows} for name, rows in lists.items()}
    found = {}
    names = list(speakers)
    for position, first in enumerate(names):
        for second in names[position + 1 :]:
            shared = len(speakers[first] & speakers[second])
            if shared:
                found[f"{first}-{second}"] = shared
    return found


def audio_seconds(path: Path) -> float:
    """The length of the audio file at ``path``, read from its header."""
    info = sf.info(str(path))
    return info.frames / info.samplerate


def load_audio(path: Path) -> np.ndarray:
    """The audio at ``path`` as mono float32 samples at ``SAMPLE_RATE``."""
    if not path.is_file():
        raise FileNotFoundError(f"{path} is not there; prepare the corpus again")
    samples, rate = sf.read(str(path), dtype="float32", always_2d=True)
    if rate != SAMPLE_RATE:
        raise ValueError(f"{path} is sampled at {rate} Hz, not {SAMPLE_RATE}")
    return samples.mean(axis=1) if samples.shape[1] > 1 else samples[:, 0]


def normalise_waveform(samples: np.ndarray) -> np.ndarray:
    """Samples scaled to zero mean and unit variance, the input a wav2vec 2.0 model expects."""
    samples = np.asarray(samples, dtype=np.float32)
    return (samples - samples.mean()) / np.sqrt(samples.var() + 1e-7)
