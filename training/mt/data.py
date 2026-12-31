"""Fetch the registered corpora, clean the aligned text and split it into train, dev and test.

Every pair is normalised, filtered and de-duplicated. The split is decided by a stable hash of the
pair's document (United Nations) or of its block of 200 lines (Europarl), so a document never
straddles two splits and every run of the same inputs produces the same files.
"""

from __future__ import annotations

import hashlib
import heapq
import io
import os
import re
import shutil
import tarfile
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from training.mt import synthetic
from training.mt.common import (
    BUCKET_SCALE,
    MtError,
    sha256_file,
    stable_hash,
    work_dir_lock,
    write_json,
)
from training.mt.config import Config
from training.mt.corpora import CORPORA, USER_AGENT, Download, Texts

BLOCK_LINES = 200
WHITESPACE = re.compile(r"\s+")
UNWANTED = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\u206a-\u206f\ufeff]"
)
SPLITS = ("train", "dev", "test")
DROP_REASONS = ("short", "long", "ratio", "misaligned", "duplicate")


@dataclass(frozen=True)
class Limits:
    min_chars: int
    max_chars: int
    max_ratio: float
    max_train_pairs: int
    dev_per_million: int
    test_per_million: int


def normalize(text: str) -> str:
    """Compose Unicode, drop control and invisible characters, collapse whitespace."""
    text = unicodedata.normalize("NFC", text)
    return WHITESPACE.sub(" ", UNWANTED.sub(" ", text)).strip()


def keep(src: str, tgt: str, limits: Limits) -> str | None:
    """Why the pair is dropped, or ``None`` to keep it."""
    for side in (src, tgt):
        if len(side) < limits.min_chars:
            return "short"
        if len(side) > limits.max_chars:
            return "long"
    if max(len(src), len(tgt)) / min(len(src), len(tgt)) > limits.max_ratio:
        return "ratio"
    return None


def split_of(key: str, limits: Limits) -> str:
    bucket = stable_hash(key)
    if bucket < limits.dev_per_million:
        return "dev"
    if bucket < limits.dev_per_million + limits.test_per_million:
        return "test"
    return "train"


def fetch(texts: Texts, download_dir: Path) -> list[Path]:
    """The archive parts of ``texts`` in ``download_dir``, downloaded and verified when missing."""
    download_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for download in texts.downloads:
        path = download_dir / download.name
        if not path.is_file() or not _matches(path, download):
            _download(download, path)
        paths.append(path)
    return paths


def _matches(path: Path, download: Download) -> bool:
    return path.stat().st_size == download.size and sha256_file(path) == download.sha256


def _download(download: Download, path: Path) -> None:
    part = path.with_name(path.name + ".part")
    request = urllib.request.Request(download.url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=120) as response, part.open("wb") as out:
            shutil.copyfileobj(response, out)
    except OSError as error:
        part.unlink(missing_ok=True)
        raise MtError(f"cannot download {download.url}: {error}") from None
    if not _matches(part, download):
        part.unlink(missing_ok=True)
        raise MtError(
            f"{download.url} does not match the pinned file (sha256 {download.sha256}, "
            f"{download.size} bytes); it will not be used"
        )
    part.replace(path)


class _Concat(io.IOBase):
    """Several files read as one stream."""

    def __init__(self, paths: list[Path]):
        super().__init__()
        self._paths = iter(paths)
        self._file = next(self._paths).open("rb")

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        chunks = []
        while size < 0 or size > 0:
            data = self._file.read(size if size > 0 else -1)
            if data:
                chunks.append(data)
                if size > 0:
                    size -= len(data)
                continue
            self._file.close()
            try:
                self._file = next(self._paths).open("rb")
            except StopIteration:
                break
        return b"".join(chunks)

    def close(self) -> None:
        self._file.close()
        super().close()


def extract(parts: list[Path], members: dict[str, Path]) -> None:
    """Copy each archive ``member`` to its path, reading the concatenated stream once."""
    wanted = {name: path for name, path in members.items() if not path.is_file()}
    if not wanted:
        return
    for path in wanted.values():
        path.parent.mkdir(parents=True, exist_ok=True)
    parts_done: dict[str, Path] = {}
    with _Concat(list(parts)) as stream, tarfile.open(fileobj=stream, mode="r|gz") as archive:
        for entry in archive:
            if entry.name not in wanted:
                continue
            part = wanted[entry.name].with_name(wanted[entry.name].name + ".part")
            source = archive.extractfile(entry)
            if source is None:
                raise MtError(f"{entry.name} in {parts[0].name} is not a regular file")
            with source, part.open("wb") as out:
                shutil.copyfileobj(source, out)
            parts_done[entry.name] = part
            if len(parts_done) == len(wanted):
                break
    missing = sorted(set(wanted) - set(parts_done))
    if missing:
        for part in parts_done.values():
            part.unlink(missing_ok=True)
        raise MtError(f"{', '.join(missing)} not found in {parts[0].name}")
    for name, part in parts_done.items():
        part.replace(wanted[name])


def aligned(
    src_file: Path, tgt_file: Path, ids_file: Path | None
) -> Iterator[tuple[str, str, str]]:
    """Source line, target line and document key per pair; unequal file lengths are refused."""
    with ExitStack() as stack:
        src = stack.enter_context(src_file.open(encoding="utf-8"))
        tgt = stack.enter_context(tgt_file.open(encoding="utf-8"))
        ids = stack.enter_context(ids_file.open(encoding="utf-8")) if ids_file else None
        number = 0
        while True:
            src_line, tgt_line = src.readline(), tgt.readline()
            ids_line = ids.readline() if ids else ""
            if not src_line and not tgt_line and not ids_line:
                return
            if not src_line or not tgt_line or (ids and not ids_line):
                raise MtError(
                    f"{src_file.name}, {tgt_file.name} and its ids are not the same length"
                )
            key = ids_line.split()[0] if ids_line.strip() else f"{number // BLOCK_LINES}"
            yield src_line, tgt_line, key
            number += 1


def limits_of(config: Config) -> Limits:
    data = config.data
    return Limits(
        min_chars=data["min_chars"],
        max_chars=data["max_chars"],
        max_ratio=data["max_ratio"],
        max_train_pairs=data["max_train_pairs"],
        dev_per_million=round(data["dev_fraction"] * BUCKET_SCALE),
        test_per_million=round(data["test_fraction"] * BUCKET_SCALE),
    )


def texts_for(source: str, corpora: dict[str, Texts] = CORPORA) -> Texts:
    try:
        return corpora[source]
    except KeyError:
        raise MtError(f"there is no fetch recipe for source {source!r}") from None


def obtain(source: str, data_dir: Path, corpora: dict[str, Texts] = CORPORA) -> dict[str, Path]:
    """Fetch ``source`` and extract its language files, as paths by language (plus ``ids``)."""
    texts = texts_for(source, corpora)
    parts = fetch(texts, data_dir / "downloads")
    files = {lang: data_dir / "raw" / f"{source}.{lang}" for lang in texts.members}
    extract(parts, {texts.members[lang]: path for lang, path in files.items()})
    return files


def _sample(full: Path, kept: Path, limit: int) -> int:
    """Keep the ``limit`` lines of ``full`` with the lowest stable hashes, in file order."""
    with full.open(encoding="utf-8") as source:
        hashes = [stable_hash(line, 1 << 64) for line in source]
    if len(hashes) <= limit:
        os.replace(full, kept)
        return len(hashes)
    cutoff = heapq.nsmallest(limit, hashes)[-1]
    count = 0
    with (
        full.open(encoding="utf-8") as source,
        kept.open("w", encoding="utf-8", newline="\n") as out,
    ):
        for line in source:
            if stable_hash(line, 1 << 64) <= cutoff:
                out.write(line)
                count += 1
    full.unlink()
    return count


def prepare(config: Config, work_dir: Path, corpora: dict[str, Texts] = CORPORA) -> dict[str, Any]:
    """Write ``data/<split>.tsv`` under ``work_dir`` and record what was read and kept."""
    if not config.sources:
        raise MtError(
            "the config names no source to fetch: put the Parley release's pairs in "
            f"{work_dir / 'data'} and start from the vocabulary stage"
        )
    # Refuse unusable synthetic pairs before anything is written or downloaded; ``encode`` adds
    # them.
    synthetic.load(config)
    with work_dir_lock(work_dir):
        return _prepare(config, work_dir, corpora)


def _prepare(config: Config, work_dir: Path, corpora: dict[str, Texts]) -> dict[str, Any]:
    data_dir = work_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    limits = limits_of(config)
    counts = dict.fromkeys(SPLITS, 0)
    dropped = dict.fromkeys(DROP_REASONS, 0)
    seen: set[bytes] = set()
    with ExitStack() as stack:
        handles = {
            split: stack.enter_context(
                (data_dir / f"{split}.full.tsv").open("w", encoding="utf-8", newline="\n")
            )
            for split in SPLITS
        }
        for source in config.sources:
            files = obtain(source, data_dir, corpora)
            for src_line, tgt_line, key in aligned(
                files[config.src], files[config.tgt], files.get("ids")
            ):
                src, tgt = normalize(src_line), normalize(tgt_line)
                if not src or not tgt:
                    dropped["misaligned"] += 1
                    continue
                reason = keep(src, tgt, limits)
                if reason is not None:
                    dropped[reason] += 1
                    continue
                digest = hashlib.blake2b(f"{src}\t{tgt}".encode(), digest_size=16).digest()
                if digest in seen:
                    dropped["duplicate"] += 1
                    continue
                seen.add(digest)
                split = split_of(key, limits)
                handles[split].write(f"{src}\t{tgt}\n")
                counts[split] += 1
    counts["train"] = _sample(
        data_dir / "train.full.tsv", data_dir / "train.tsv", limits.max_train_pairs
    )
    for split in ("dev", "test"):
        os.replace(data_dir / f"{split}.full.tsv", data_dir / f"{split}.tsv")
    record = {
        "sources": config.sources,
        "dataset": config.raw["dataset"],
        "direction": config.raw["direction"],
        "limits": asdict(limits),
        "pairs": counts,
        "dropped": dropped,
        "sha256": {f"{split}.tsv": sha256_file(data_dir / f"{split}.tsv") for split in SPLITS},
    }
    write_json(data_dir / "prepare.json", record)
    return record
