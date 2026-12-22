"""Multilingual LibriSpeech (SLR94): one utterance list per split of one language.

An Opus archive unpacks to ``mls_<language>_opus/<split>/``, holding ``transcripts.txt`` with one
``<utterance id>\\t<transcript>`` line per utterance and ``audio/<speaker>/<book>/<id>.opus``.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from training.asr.corpus import Utterance, audio_seconds, write_list
from training.asr.prepare import common

SPLITS = ("train", "dev", "test")
URL = "https://dl.fbaipublicfiles.com/mls/mls_{language}_opus.tar.gz"
ARCHIVE_MD5 = {
    "dutch": "96658c55ef85993a56cf2efbf6f83f57",
    "english": "60390221eec6f456611563b37f0b052c",
    "french": "b4716b2fd4f67b07c17c6b2a6068641f",
    "german": "b24a9dfd3a8dd1aeabc1341982cc4775",
    "italian": "ca5a74d7e97cc62635022719e0ef529d",
    "polish": "21f83647876c61566c96fdc6298a7b65",
    "portuguese": "4dbd6cbdda61268e5d26c4117b0bf769",
    "spanish": "a2c4b0ff02a71f10ddb21beffbe640ce",
}


def collect(split: Path, root: Path) -> list[Utterance]:
    """Every utterance of an unpacked split, with paths relative to ``root``."""
    transcripts = split / "transcripts.txt"
    if not transcripts.is_file():
        raise FileNotFoundError(f"{transcripts} is not an unpacked MLS split")
    audio = {path.stem: path for path in (split / "audio").rglob("*.opus")}
    rows = []
    for number, line in enumerate(transcripts.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        utterance_id, separator, text = line.partition("\t")
        if not separator or utterance_id not in audio:
            problem = "has no tab" if not separator else f"names no audio file ({utterance_id})"
            raise ValueError(f"{transcripts}: line {number} {problem}")
        path = audio[utterance_id]
        rows.append(
            Utterance(
                utterance_id,
                path.relative_to(root).as_posix(),
                text.strip(),
                audio_seconds(path),
                utterance_id.partition("_")[0],
            )
        )
    return rows


def parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="python -m training.asr.prepare.mls",
        description="Write <root>/mls/<language>/<split>.jsonl for each MLS split.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parse = parser()
    parse.add_argument("--root", type=Path, default=Path("data"), help="the data directory")
    parse.add_argument("--language", choices=sorted(ARCHIVE_MD5), default="spanish")
    parse.add_argument("--splits", nargs="+", choices=SPLITS, default=list(SPLITS))
    parse.add_argument("--archives", type=Path, help="where downloaded archives already are")
    parse.add_argument("--download", action="store_true", help="download the archive")
    parse.add_argument("--keep-archives", action="store_true")
    parse.add_argument("--limit", type=int, help="keep only the first N utterances of a split")
    args = parse.parse_args(argv)

    home = args.root / "mls"
    unpacked = home / f"mls_{args.language}_opus"
    if not all((unpacked / split / "transcripts.txt").is_file() for split in args.splits):
        archive = common.find_or_fetch(
            f"mls_{args.language}_opus.tar.gz",
            URL.format(language=args.language),
            home / "archives",
            archives=args.archives,
            download=args.download,
            md5=ARCHIVE_MD5[args.language],
        )
        if archive is None:
            print(
                f"MLS {args.language} is not unpacked and its archive was not found: "
                "pass --download or --archives DIR",
                file=sys.stderr,
            )
            return 2
        common.untar(archive.path, home, keep=args.keep_archives or not archive.downloaded)
    lists = {}
    for split in args.splits:
        lists[split] = collect(unpacked / split, args.root)[: args.limit]
        write_list(home / args.language / f"{split}.jsonl", lists[split])
    common.report(lists)
    return 0


if __name__ == "__main__":
    sys.exit(main())
