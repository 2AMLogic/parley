"""Shared by the corpus scripts: fetching an archive, checking it, unpacking it and reporting."""

from __future__ import annotations

import hashlib
import shutil
import tarfile
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from training.asr.corpus import Utterance, list_stats, speaker_overlap

CHUNK = 1 << 20
USER_AGENT = "parley-asr (https://github.com/2AMLogic/parley)"


def md5_of(path: Path) -> str:
    """The MD5 checksum of the file at ``path``."""
    digest = hashlib.md5()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def check_md5(path: Path, md5: str) -> None:
    found = md5_of(path)
    if found != md5:
        raise ValueError(f"{path}: md5 {found} is not the published {md5}; the file is corrupt")


def fetch(url: str, path: Path, md5: str | None = None) -> Path:
    """Download ``url`` to ``path``, resuming a partial file; a finished file is kept."""
    if path.is_file():
        if md5 is not None:
            check_md5(path, md5)
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    offset = partial.stat().st_size if partial.is_file() else 0
    headers = {"User-Agent": USER_AGENT}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    try:
        response = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120)
    except urllib.error.URLError as error:
        raise RuntimeError(f"could not download {url}: {error}") from error
    with response, partial.open("ab" if offset and response.status == 206 else "wb") as out:
        shutil.copyfileobj(response, out, CHUNK)
    if md5 is not None:
        check_md5(partial, md5)
    partial.replace(path)
    return path


@dataclass(frozen=True)
class Archive:
    """An archive on disk, and whether this run downloaded it (so may delete it afterwards)."""

    path: Path
    downloaded: bool


def find_or_fetch(
    name: str,
    url: str,
    store: Path,
    *,
    archives: Path | None,
    download: bool,
    md5: str | None,
) -> Archive | None:
    """The archive ``name``: from ``archives`` if it is there, else from ``store``, else
    downloaded into ``store`` when ``download`` is set, else ``None``."""
    for path in (archives / name if archives is not None else None, store / name):
        if path is not None and path.is_file():
            if md5 is not None:
                check_md5(path, md5)
            return Archive(path, downloaded=False)
    if not download:
        return None
    return Archive(fetch(url, store / name, md5), downloaded=True)


def untar(archive: Path, into: Path, *, keep: bool = False) -> None:
    """Unpack every member of ``archive`` under ``into``, then delete it unless ``keep``."""
    into.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tar:
        try:
            tar.extractall(into, filter="data")
        except TypeError:
            for member in tar.getmembers():
                _safe(member.name)
            tar.extractall(into)
    if not keep:
        archive.unlink()


def untar_only(
    archive: Path, into: Path, wanted: Callable[[str], bool], *, strip: str = "", keep: bool = False
) -> list[str]:
    """Copy out of an uncompressed tar only the members ``wanted`` names; return their names.

    ``strip`` is removed from the front of each member name to make its path under ``into``.
    """
    found = []
    with tarfile.open(archive, "r:") as tar:
        for member in tar:
            if not member.isfile() or not wanted(member.name):
                continue
            relative = _safe(member.name[len(strip) :] if strip else member.name)
            target = into / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            with source, target.open("wb") as out:
                shutil.copyfileobj(source, out, CHUNK)
            found.append(member.name)
    if not keep:
        archive.unlink()
    return found


def _safe(name: str) -> Path:
    path = Path(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"refusing to unpack {name!r} outside the data directory")
    return path


def report(lists: Mapping[str, Sequence[Utterance]], out=None) -> None:
    """Print what each list holds, and which speakers appear in more than one of them."""
    for name, rows in lists.items():
        stats = list_stats(rows)
        print(
            f"{name}: {stats['utterances']} utterances, {stats['hours']} hours, "
            f"{stats['speakers']} speakers",
            file=out,
        )
    for pair, shared in speaker_overlap(lists).items():
        print(f"warning: {shared} speakers appear in both {pair}", file=out)
