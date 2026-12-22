"""LibriSpeech (SLR12): read English speech, one utterance list per split.

Each split unpacks to ``LibriSpeech/<split>/<speaker>/<chapter>/`` holding the FLAC files and a
``<speaker>-<chapter>.trans.txt`` with one ``<utterance id> <TRANSCRIPT>`` line per file.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from training.asr.corpus import Utterance, audio_seconds, write_list
from training.asr.prepare import common

SPLITS = (
    "train-clean-100",
    "train-clean-360",
    "train-other-500",
    "dev-clean",
    "dev-other",
    "test-clean",
    "test-other",
)
URL = "https://www.openslr.org/resources/12/{split}.tar.gz"
MD5 = {
    "train-clean-100": "2a93770f6d5c6c964bc36631d331a522",
    "train-clean-360": "c0e676e450a7ff2f54aeade5171606fa",
    "train-other-500": "d1a0fd59409feb2c614ce4d30c387708",
    "dev-clean": "42e2234ba48799c1f50f24a7926300a1",
    "dev-other": "c8d0bcc9cca99d4f8b62fcc847357931",
    "test-clean": "32fa31d27d2e1cad72775fee3f4849a9",
    "test-other": "fb5a50374b501bb3bac4815ee91d3135",
}


def collect(split: Path, root: Path) -> list[Utterance]:
    """Every utterance of an unpacked split, with paths relative to ``root``."""
    if not split.is_dir():
        raise FileNotFoundError(f"{split} is not an unpacked LibriSpeech split")
    rows = []
    for transcripts in sorted(split.rglob("*.trans.txt")):
        chapter = transcripts.parent
        for line in transcripts.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            utterance_id, _, text = line.partition(" ")
            audio = chapter / f"{utterance_id}.flac"
            if not audio.is_file():
                raise FileNotFoundError(f"{audio} is named by a transcript but is not there")
            rows.append(
                Utterance(
                    utterance_id,
                    audio.relative_to(root).as_posix(),
                    text.strip(),
                    audio_seconds(audio),
                    chapter.parent.name,
                )
            )
    return rows


def parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="python -m training.asr.prepare.librispeech",
        description="Write <root>/librispeech/<split>.jsonl for each LibriSpeech split.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parse = parser()
    parse.add_argument("--root", type=Path, default=Path("data"), help="the data directory")
    parse.add_argument("--splits", nargs="+", choices=SPLITS, default=list(SPLITS))
    parse.add_argument("--archives", type=Path, help="where downloaded archives already are")
    parse.add_argument("--download", action="store_true", help="download missing archives")
    parse.add_argument("--keep-archives", action="store_true")
    parse.add_argument("--limit", type=int, help="keep only the first N utterances of a split")
    args = parse.parse_args(argv)

    home = args.root / "librispeech"
    lists = {}
    for split in args.splits:
        unpacked = home / "LibriSpeech" / split
        if not unpacked.is_dir():
            archive = common.find_or_fetch(
                f"{split}.tar.gz",
                URL.format(split=split),
                home / "archives",
                archives=args.archives,
                download=args.download,
                md5=MD5[split],
            )
            if archive is None:
                print(
                    f"{split} is not unpacked and its archive was not found: "
                    "pass --download or --archives DIR",
                    file=sys.stderr,
                )
                return 2
            common.untar(archive.path, home, keep=args.keep_archives or not archive.downloaded)
        lists[split] = collect(unpacked, args.root)[: args.limit]
        write_list(home / f"{split}.jsonl", lists[split])
    common.report(lists)
    return 0


if __name__ == "__main__":
    sys.exit(main())
