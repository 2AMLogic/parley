"""VoxPopuli transcribed data: one utterance list per split of one language.

The annotations name a parliament recording and the pieces of it that make up each utterance;
this script cuts those pieces out of the recordings as Ogg Vorbis, as VoxPopuli's own scripts do.
The annotation file also carries the output of Meta AI's recogniser: that column is dropped when
the file is read and never reaches a list (CLAUDE.md rule 3).
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
import tarfile
import zlib
from collections.abc import Sequence
from multiprocessing import get_context
from pathlib import Path

import numpy as np
import soundfile as sf

from training.asr.corpus import Utterance, atomic_output, audio_seconds, write_list
from training.asr.prepare import common

ASR_LANGUAGES = (
    "en",
    "de",
    "fr",
    "es",
    "pl",
    "it",
    "ro",
    "hu",
    "cs",
    "nl",
    "fi",
    "hr",
    "sk",
    "sl",
    "et",
    "lt",
)
SPLITS = ("train", "dev", "test")
BASE_URL = "https://dl.fbaipublicfiles.com/voxpopuli"
ANNOTATIONS = BASE_URL + "/annotations/asr/asr_{lang}.tsv.gz"
RECORDINGS = BASE_URL + "/audios/original_{year}.tar"
COLUMNS = ("id_", "session_id", "speaker_id", "original_text", "vad", "split")


def _check_annotations(path: Path) -> None:
    # Reading through the gzip trailer verifies the size and CRC, including on legacy caches.
    try:
        with gzip.open(path, "rb") as stream:
            if not stream.read(common.CHUNK):
                raise ValueError(f"{path}: empty annotations")
            while stream.read(common.CHUNK):
                pass
    except (EOFError, gzip.BadGzipFile, zlib.error) as error:
        raise ValueError(f"{path}: incomplete or invalid gzip file") from error


def _check_recordings(path: Path) -> None:
    # Walk the headers without reading the audio. tarfile accepts EOF between members,
    # so check for the tar end marker at the end of the last declared member.
    try:
        with tarfile.open(path, "r:") as tar:
            tar.getmembers()
            tar.fileobj.seek(tar.offset)
            end_marker = bytes(2 * tarfile.BLOCKSIZE)
            if tar.fileobj.read(len(end_marker)) != end_marker:
                raise ValueError(f"{path}: missing tar end marker")
    except tarfile.ReadError as error:
        raise ValueError(f"{path}: incomplete or invalid tar file") from error


def read_annotations(path: Path) -> list[dict]:
    """Every annotation row, keeping only the columns a list may draw on."""
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="|")
        missing = [column for column in COLUMNS if column not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path}: no column {missing[0]!r}")
        return [{column: row[column] for column in COLUMNS} for row in reader]


def select(rows: Sequence[dict], splits: Sequence[str], limit: int | None = None) -> list[dict]:
    """The rows of ``splits`` in file order, at most ``limit`` of each split."""
    chosen = []
    for split in splits:
        taken = 0
        for row in rows:
            if row["split"] == split and (limit is None or taken < limit):
                chosen.append(row)
                taken += 1
    return chosen


def sessions(rows: Sequence[dict]) -> dict[str, list[str]]:
    """The recordings the rows need, by year: ``{"2019": ["20190114-0900-PLENARY", ...]}``."""
    found: dict[str, set[str]] = {}
    for row in rows:
        found.setdefault(row["session_id"][:4], set()).add(row["session_id"])
    return {year: sorted(names) for year, names in sorted(found.items())}


def _audio_info(path: Path):
    if path.is_file():
        try:
            return sf.info(path)
        except sf.LibsndfileError:
            pass
    return None


def cut_session(recording: Path, rows: list[dict], out_dir: Path) -> list[tuple[dict, Path]]:
    """Cut every row's pieces out of ``recording`` into ``out_dir``; return each with its file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    session = rows[0]["session_id"]
    cut = []
    with sf.SoundFile(str(recording)) as source:
        rate = source.samplerate
        total = len(source)
        for row in rows:
            target = out_dir / f"{session}-{row['id_']}.ogg"
            spans = [
                (min(int(float(start) * rate), total), min(int(float(end) * rate), total))
                for start, end in json.loads(row["vad"])
            ]
            expected = sum(max(last - first, 0) for first, last in spans)
            info = _audio_info(target)
            if info is None or (info.frames, info.samplerate, info.channels) != (
                expected,
                rate,
                source.channels,
            ):
                pieces = []
                for first, last in spans:
                    source.seek(first)
                    pieces.append(source.read(max(last - first, 0), dtype="float32"))
                with atomic_output(target) as temporary:
                    sf.write(
                        temporary, np.concatenate(pieces), rate, format="OGG", subtype="VORBIS"
                    )
            cut.append((row, target))
    return cut


def collect(cut: Sequence[tuple[dict, Path]], root: Path) -> list[Utterance]:
    """The utterances of ``cut``, in its order, with paths relative to the data root."""
    return [
        Utterance(
            f"{row['session_id']}-{row['id_']}",
            path.relative_to(root).as_posix(),
            row["original_text"],
            audio_seconds(path),
            row["speaker_id"],
        )
        for row, path in cut
    ]


def parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="python -m training.asr.prepare.voxpopuli",
        description=(
            "Cut VoxPopuli transcribed data and write <root>/voxpopuli/<lang>/<split>.jsonl."
        ),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parse = parser()
    parse.add_argument("--root", type=Path, default=Path("data"), help="the data directory")
    parse.add_argument("--lang", choices=ASR_LANGUAGES, required=True)
    parse.add_argument("--splits", nargs="+", choices=SPLITS, default=list(SPLITS))
    parse.add_argument(
        "--limit",
        type=int,
        help="write the first N utterances per split to samples/N/<split>.jsonl",
    )
    parse.add_argument("--archives", type=Path, help="where downloaded archives already are")
    parse.add_argument("--download", action="store_true", help="download missing recordings")
    parse.add_argument("--keep-archives", action="store_true")
    parse.add_argument("--keep-raw", action="store_true", help="keep the whole recordings")
    parse.add_argument("--workers", type=int, default=1, help="recordings cut at once")
    args = parse.parse_args(argv)

    home = args.root / "voxpopuli"
    annotations = home / "annotations" / f"asr_{args.lang}.tsv.gz"
    common.fetch(ANNOTATIONS.format(lang=args.lang), annotations, check=_check_annotations)
    rows = select(read_annotations(annotations), args.splits, args.limit)
    if not rows:
        print(f"{annotations}: no rows in {', '.join(args.splits)}", file=sys.stderr)
        return 2

    raw = home / "raw_audios"
    transcribed = home / "transcribed_data"
    for year, names in sessions(rows).items():
        sizes = {}
        for name in names:
            path = raw / year / f"{name}_original.ogg"
            info = _audio_info(path)
            sizes[f"original/{year}/{path.name}"] = (
                path.stat().st_size if info is not None and info.frames > 0 else None
            )
        missing = None in sizes.values()
        archive_name = f"original_{year}.tar"
        store = home / "archives"
        archive = common.find_or_fetch(
            archive_name,
            RECORDINGS.format(year=year),
            store,
            archives=args.archives,
            download=args.download and (missing or (store / archive_name).is_file()),
            md5=None,
            check=_check_recordings,
        )
        if archive is None:
            if not missing:
                continue
            print(
                f"the {year} recordings are missing and their archive was not found: "
                "pass --download or --archives DIR",
                file=sys.stderr,
            )
            return 2
        common.untar_only(
            archive.path,
            raw,
            sizes,
            strip="original/",
            keep=args.keep_archives or not archive.downloaded,
        )

    grouped: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        grouped.setdefault((row["session_id"][:4], row["session_id"]), []).append(row)
    tasks = [
        (raw / year / f"{session}_original.ogg", session_rows, transcribed / args.lang / year)
        for (year, session), session_rows in sorted(grouped.items())
    ]
    if args.workers > 1:
        with get_context("spawn").Pool(args.workers) as pool:
            cuts = pool.starmap(cut_session, tasks)
    else:
        cuts = [cut_session(*task) for task in tasks]
    if not args.keep_raw:
        for recording, _, _ in tasks:
            recording.unlink()

    lists = {split: [] for split in args.splits}
    for cut in cuts:
        for utterance, (row, _) in zip(collect(cut, args.root), cut, strict=True):
            lists[row["split"]].append(utterance)
    for split, utterances in lists.items():
        write_list(common.manifest_path(home / args.lang, split, args.limit), utterances)
    common.report(lists)
    return 0


if __name__ == "__main__":
    sys.exit(main())
