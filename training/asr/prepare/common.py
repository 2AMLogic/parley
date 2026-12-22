"""Shared by the corpus scripts: fetching an archive, checking it, unpacking it and reporting."""

from __future__ import annotations

import hashlib
import re
import shutil
import tarfile
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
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


def manifest_path(directory: Path, split: str, limit: int | None) -> Path:
    """Keep full and sampled manifests distinct, including samples with different limits."""
    if limit is not None:
        directory = directory / "samples" / str(limit)
    return directory / f"{split}.jsonl"


def _check_file(path: Path, md5: str | None, check: Callable[[Path], None] | None) -> None:
    if md5 is not None:
        check_md5(path, md5)
    if check is not None:
        check(path)


def _download(url: str, path: Path, offset: int) -> None:
    headers = {"User-Agent": USER_AGENT}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=120) as response:
        length = response.headers.get("Content-Length")
        expected = int(length) if length is not None else None
        append = response.status == 206
        if append:
            match = re.fullmatch(
                r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
            )
            if not match:
                raise ValueError(f"{url}: missing or invalid Content-Range")
            first, last, total = map(int, match.groups())
            if first != offset or first > last or last + 1 != total:
                raise ValueError(f"{url}: unexpected Content-Range for offset {offset}")
            if expected is not None and expected != last - first + 1:
                raise ValueError(f"{url}: Content-Length disagrees with Content-Range")
            expected = total
        with path.open("ab" if append and offset else "wb") as out:
            shutil.copyfileobj(response, out, CHUNK)
            received = out.tell()
        if expected is not None and received != expected:
            raise EOFError(f"{url}: received {received} of {expected} bytes")


def fetch(
    url: str, path: Path, md5: str | None = None, *, check: Callable[[Path], None] | None = None
) -> Path:
    """Reuse a verified file or publish a checked download. Keep short transfers for retry."""
    if path.is_file():
        try:
            _check_file(path, md5, check)
        except ValueError:
            pass  # Older downloads could leave a truncated file at the final path.
        else:
            return path
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    offset = part.stat().st_size if part.is_file() else 0
    try:
        try:
            _download(url, part, offset)
        except ValueError:
            if not offset:
                raise
            # A server can return an unusable range. Request the whole resource instead.
            _download(url, part, 0)
        except urllib.error.HTTPError as error:
            if not offset or error.code != 416:
                raise
            error.close()
            _download(url, part, 0)
    except urllib.error.URLError as error:
        raise RuntimeError(f"could not download {url}: {error}") from error
    try:
        _check_file(part, md5, check)
    except ValueError:
        part.unlink()  # Retrying a corrupt prefix would reproduce the same bad file.
        raise
    part.replace(path)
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
    check: Callable[[Path], None] | None = None,
) -> Archive | None:
    """Prefer an operator-supplied archive, then the local cache or a new download."""
    cached = store / name
    if archives is not None and (archives / name).is_file():
        path = archives / name
    elif download:
        existed = cached.is_file()
        return Archive(fetch(url, cached, md5, check=check), downloaded=not existed)
    elif cached.is_file():
        path = cached
    else:
        return None
    _check_file(path, md5, check)
    return Archive(path, downloaded=False)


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
