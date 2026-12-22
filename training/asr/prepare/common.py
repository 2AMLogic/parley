"""Shared by the corpus scripts: fetching an archive, checking it, unpacking it and reporting."""

from __future__ import annotations

import hashlib
import shutil
import tarfile
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from training.asr.corpus import Utterance, atomic_output, list_stats, speaker_overlap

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


def ensure_unpacked(
    name: str,
    url: str,
    home: Path,
    *,
    unpacked: bool,
    archives: Path | None,
    download: bool,
    keep: bool,
    md5: str,
) -> bool:
    """Recover an unfinished extraction, or use a separately unpacked corpus."""
    state = home / f".{name}.state"
    previous = state.read_text() if state.is_file() else None
    if unpacked and previous == md5:
        return True

    # Older preparations and manually unpacked data have no receipt. If an archive
    # is available, replay it once to restore even entirely missing chapters.
    needs_archive = not unpacked or previous is not None
    archive = find_or_fetch(
        name,
        url,
        home / "archives",
        archives=archives,
        download=download and needs_archive,
        md5=md5,
    )
    if archive is None:
        return not needs_archive

    home.mkdir(parents=True, exist_ok=True)
    state.write_text("extracting")
    with TemporaryDirectory(dir=home, prefix=".unpack-") as staging:
        with tarfile.open(archive.path) as tar:
            if hasattr(tarfile, "data_filter"):
                tar.extractall(staging, filter="data")
            else:
                for member in tar.getmembers():
                    _safe(member.name)
                tar.extractall(staging)
        for entry in Path(staging).iterdir():
            _publish_entry(entry, home / entry.name)
    with atomic_output(state) as complete:
        complete.write_text(md5)
    if archive.downloaded and not keep:
        archive.path.unlink()
    return True


def _publish_entry(source: Path, target: Path) -> None:
    # Move new splits as a unit. Overlay complete members when repairing an existing
    # split or adding another split beneath the shared LibriSpeech directory.
    if source.is_dir() and not source.is_symlink() and target.is_dir() and not target.is_symlink():
        for entry in source.iterdir():
            _publish_entry(entry, target / entry.name)
    else:
        source.replace(target)


def untar_only(
    archive: Path, into: Path, sizes: Mapping[str, int | None], *, strip: str, keep: bool
) -> None:
    """Restore selected tar members. A cached size of None means absent or unreadable."""
    missing = {name for name, size in sizes.items() if size is None}
    with tarfile.open(archive, "r:") as tar:
        for member in tar:
            if not member.isfile() or member.name not in sizes or sizes[member.name] == member.size:
                continue
            target = into / _safe(member.name.removeprefix(strip))
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as source, atomic_output(target) as temporary:
                with temporary.open("wb") as out:
                    shutil.copyfileobj(source, out, CHUNK)
            missing.discard(member.name)
    if missing:
        raise ValueError(f"{archive} lacks requested recording {min(missing)}")
    if not keep:
        archive.unlink()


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
