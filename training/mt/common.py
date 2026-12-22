"""Shared helpers: errors, hashing, run records and the special token ids."""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
from pathlib import Path
from typing import Any

REGISTER_FILE = "sources.yml"
BUCKET_SCALE = 1_000_000
SPECIALS = ("<pad>", "<unk>", "<s>", "</s>")
PAD, UNK, BOS, EOS = range(len(SPECIALS))
CHECKPOINT_FORMAT = "parley-mt"


class MtError(Exception):
    """The pipeline refuses to continue. The message says why."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stable_hash(text: str, scale: int = BUCKET_SCALE) -> int:
    """A repeatable number below ``scale`` for ``text``, the same in every Python process."""
    return (
        int.from_bytes(hashlib.blake2b(text.encode("utf-8"), digest_size=8).digest(), "big") % scale
    )


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def register_root(start: Path) -> Path:
    """The nearest directory at or above ``start`` that holds the source register."""
    resolved = start.resolve()
    for directory in (resolved, *resolved.parents):
        if (directory / REGISTER_FILE).is_file():
            return directory
    raise MtError(f"{REGISTER_FILE} not found at or above {start}")


def git_commit(root: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout.strip() or None


def environment() -> dict[str, Any]:
    import sacrebleu
    import tokenizers
    import torch

    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "torch": str(torch.__version__),
        "tokenizers": tokenizers.__version__,
        "sacrebleu": sacrebleu.__version__,
    }
