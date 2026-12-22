"""Helpers for the ASR tests: a valid config, a function that writes one, and small audio files."""

import gzip
import io
import tarfile

import numpy as np
import soundfile as sf
import yaml

RATE = 16000
REVISION = "0" * 40
CHECKPOINT = "facebook/wav2vec2-base"


def config_data(**overrides):
    """A valid config that fine-tunes an accepted checkpoint on an accepted dataset.

    A nested mapping in ``overrides`` is merged into its section, except ``init``, which replaces
    the whole section.
    """
    data = {
        "name": "asr-en-base",
        "language": "en",
        "init": {
            "mode": "pretrained",
            "source": "ckpt-accepted",
            "checkpoint": CHECKPOINT,
            "revision": REVISION,
        },
        "sources": ["ckpt-accepted", "librispeech"],
        "data": {
            "train": ["librispeech/en/train.jsonl"],
            "dev": ["librispeech/en/dev.jsonl"],
            "max_seconds": 30.0,
            "min_seconds": 1.0,
        },
        "train": {"epochs": 3, "learning_rate": 3.0e-5},
    }
    return _merge(data, overrides)


def _merge(data, overrides):
    merged = {key: _copy(value) for key, value in data.items()}
    for key, value in overrides.items():
        if key != "init" and isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = _copy(value)
    return merged


def _copy(value):
    return yaml.safe_load(yaml.safe_dump(value))


def write_config(directory, data):
    """Write ``data`` (a mapping, or YAML text) to ``<directory>/model.yml`` and return its path."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "model.yml"
    text = data if isinstance(data, str) else yaml.safe_dump(data, sort_keys=False)
    path.write_text(text, encoding="utf-8")
    return path


def tone(seconds, rate=RATE, frequency=220.0, seed=0):
    """A quiet sine wave with a little noise, as int16 samples."""
    time = np.arange(int(seconds * rate)) / rate
    rng = np.random.default_rng(seed)
    return (9000 * np.sin(2 * np.pi * frequency * time) + rng.integers(-50, 50, time.size)).astype(
        np.int16
    )


def write_audio(path, seconds, rate=RATE, format=None, subtype=None, seed=0):
    """Write ``seconds`` of a tone to ``path``; return the path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix in (".opus", ".ogg"):
        format = "OGG"
        subtype = "OPUS" if path.suffix == ".opus" else "VORBIS"
    sf.write(str(path), tone(seconds, rate, seed=seed), rate, format=format, subtype=subtype)
    return path


def audio_bytes(seconds, format="FLAC"):
    buffer = io.BytesIO()
    sf.write(buffer, tone(seconds), RATE, format=format)
    return buffer.getvalue()


def run_main(module, *args):
    """Call a corpus script's ``main`` with paths turned into text."""
    return module.main([str(arg) for arg in args])


def write_gzip(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write(text)
    return path


def make_archive(path, files):
    """Write a gzipped tar of ``files`` (a mapping of member name to bytes) at ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path
