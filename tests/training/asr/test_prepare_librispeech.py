"""LibriSpeech: every transcript line of a split, with the audio it names."""

import shutil
import tarfile
from pathlib import Path

import pytest

from tests.training.asr.support import audio_bytes, make_archive, run_main, write_audio
from training.asr.corpus import read_list
from training.asr.prepare import common, librispeech

CHAPTER = "LibriSpeech/dev-clean/103/1240"
TRANSCRIPTS = "103-1240-00001  HELLO WORLD\n103-1240-00002  IT'S A TEST\n"
MEMBERS = {
    f"{CHAPTER}/103-1240.trans.txt": TRANSCRIPTS.encode(),
    f"{CHAPTER}/103-1240-00001.flac": audio_bytes(1.0),
    f"{CHAPTER}/103-1240-00002.flac": audio_bytes(2.0),
}


def split_dir(tmp_path):
    return tmp_path / "LibriSpeech" / "dev-clean"


def archive_at(path, members=MEMBERS):
    return make_archive(path, members)


def copy_archive(archive, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    return shutil.copy(archive, path)


class TestCollect:
    def test_every_transcript_line_becomes_an_utterance(self, tmp_path):
        write_audio(tmp_path / CHAPTER / "103-1240-00001.flac", 2.0)
        write_audio(tmp_path / CHAPTER / "103-1240-00002.flac", 3.5)
        (tmp_path / CHAPTER / "103-1240.trans.txt").write_text(TRANSCRIPTS)

        rows = librispeech.collect(split_dir(tmp_path), tmp_path)

        assert [(row.id, row.speaker, row.text) for row in rows] == [
            ("103-1240-00001", "103", "HELLO WORLD"),
            ("103-1240-00002", "103", "IT'S A TEST"),
        ]
        assert rows[0].audio == f"{CHAPTER}/103-1240-00001.flac"
        assert rows[1].seconds == pytest.approx(3.5)

    def test_a_transcript_line_without_audio_is_an_error(self, tmp_path):
        (tmp_path / CHAPTER).mkdir(parents=True)
        (tmp_path / CHAPTER / "103-1240.trans.txt").write_text(TRANSCRIPTS)

        with pytest.raises(FileNotFoundError, match="103-1240-00001"):
            librispeech.collect(split_dir(tmp_path), tmp_path)

    def test_a_missing_split_directory_is_an_error(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="dev-clean"):
            librispeech.collect(split_dir(tmp_path), tmp_path)


class TestMain:
    def setUp(self, tmp_path, monkeypatch):
        archive = archive_at(tmp_path / "archives" / "dev-clean.tar.gz")
        monkeypatch.setattr(librispeech, "MD5", {"dev-clean": common.md5_of(archive)})
        return archive

    def test_an_archive_found_for_the_run_is_checked_then_kept(self, tmp_path, capsys, monkeypatch):
        archive = self.setUp(tmp_path, monkeypatch)
        root = tmp_path / "data"

        code = run_main(
            librispeech,
            "--root",
            root,
            "--splits",
            "dev-clean",
            "--archives",
            tmp_path / "archives",
        )

        assert code == 0
        rows = read_list(root / "librispeech" / "dev-clean.jsonl")
        assert [row.id for row in rows] == ["103-1240-00001", "103-1240-00002"]
        assert (root / "librispeech" / CHAPTER).is_dir()
        assert archive.exists()
        assert "dev-clean: 2 utterances" in capsys.readouterr().out

    def test_an_archive_the_run_downloads_is_removed_after_unpacking(self, tmp_path, monkeypatch):
        archive = self.setUp(tmp_path, monkeypatch)
        monkeypatch.setattr(
            common,
            "_download",
            lambda url, path, offset: copy_archive(archive, path),
        )
        root = tmp_path / "data"

        code = run_main(librispeech, "--root", root, "--splits", "dev-clean", "--download")

        assert code == 0
        assert (root / "librispeech" / "dev-clean.jsonl").is_file()
        assert not (root / "librispeech" / "archives" / "dev-clean.tar.gz").exists()

    def test_a_downloaded_archive_stays_when_asked(self, tmp_path, monkeypatch):
        archive = self.setUp(tmp_path, monkeypatch)
        monkeypatch.setattr(
            common,
            "_download",
            lambda url, path, offset: copy_archive(archive, path),
        )
        root = tmp_path / "data"

        code = run_main(
            librispeech, "--root", root, "--splits", "dev-clean", "--download", "--keep-archives"
        )

        assert code == 0
        assert (root / "librispeech" / "archives" / "dev-clean.tar.gz").exists()

    def test_an_archive_that_fails_its_checksum_is_refused(self, tmp_path, monkeypatch):
        archive = archive_at(tmp_path / "archives" / "dev-clean.tar.gz", {f"{CHAPTER}/x": b"x"})
        monkeypatch.setattr(librispeech, "MD5", {"dev-clean": "0" * 32})

        with pytest.raises(ValueError, match="md5"):
            run_main(
                librispeech,
                "--root",
                tmp_path / "data",
                "--splits",
                "dev-clean",
                "--archives",
                tmp_path / "archives",
            )
        assert archive.exists()

    def test_retry_restores_a_missing_chapter_from_the_archive(self, tmp_path, monkeypatch):
        root = tmp_path / "data"
        home = root / "librispeech"
        for member, payload in MEMBERS.items():
            path = home / member
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        chapter = "LibriSpeech/dev-clean/104/1"
        members = {
            **MEMBERS,
            f"{chapter}/104-1.trans.txt": b"104-1-00001  SECOND CHAPTER\n",
            f"{chapter}/104-1-00001.flac": audio_bytes(0.5),
        }
        archive = archive_at(tmp_path / "archives/dev-clean.tar.gz", members)
        monkeypatch.setitem(librispeech.MD5, "dev-clean", common.md5_of(archive))

        assert (
            run_main(
                librispeech, "--root", root, "--splits", "dev-clean", "--archives", archive.parent
            )
            == 0
        )
        assert [row.id for row in read_list(home / "dev-clean.jsonl")] == [
            "103-1240-00001",
            "103-1240-00002",
            "104-1-00001",
        ]

    def test_an_interrupted_extraction_cannot_publish_a_partial_list(self, tmp_path, monkeypatch):
        archive = self.setUp(tmp_path, monkeypatch)
        home = tmp_path / "data/librispeech"
        args = ["--root", home.parent, "--splits", "dev-clean", "--archives", archive.parent]

        def interrupt(tar, destination, **kwargs):
            (Path(destination) / CHAPTER).mkdir(parents=True)
            raise OSError("interrupted")

        with monkeypatch.context() as patch:
            patch.setattr(tarfile.TarFile, "extractall", interrupt)
            with pytest.raises(OSError, match="interrupted"):
                run_main(librispeech, *args)
        assert not (home / CHAPTER).exists()
        assert not (home / "dev-clean.jsonl").exists()
        assert run_main(librispeech, *args) == 0
        assert len(read_list(home / "dev-clean.jsonl")) == 2

    def test_an_extracted_split_is_not_extracted_again(self, tmp_path):
        write_audio(tmp_path / "data" / "librispeech" / CHAPTER / "103-1240-00001.flac", 1.0)
        (tmp_path / "data" / "librispeech" / CHAPTER / "103-1240.trans.txt").write_text(
            "103-1240-00001  HELLO WORLD\n"
        )

        code = run_main(librispeech, "--root", tmp_path / "data", "--splits", "dev-clean")

        assert code == 0
        assert len(read_list(tmp_path / "data" / "librispeech" / "dev-clean.jsonl")) == 1

    def test_a_missing_archive_without_download_is_reported(self, tmp_path, capsys):
        code = run_main(librispeech, "--root", tmp_path / "data", "--splits", "dev-clean")

        assert code == 2
        assert "--download" in capsys.readouterr().err

    def test_a_limit_keeps_the_first_utterances_of_a_split(self, tmp_path):
        write_audio(tmp_path / "data" / "librispeech" / CHAPTER / "103-1240-00001.flac", 1.0)
        write_audio(tmp_path / "data" / "librispeech" / CHAPTER / "103-1240-00002.flac", 1.0)
        (tmp_path / "data" / "librispeech" / CHAPTER / "103-1240.trans.txt").write_text(TRANSCRIPTS)

        args = ("--root", tmp_path / "data", "--splits", "dev-clean")
        home = tmp_path / "data/librispeech"
        assert run_main(librispeech, *args) == 0
        full = (home / "dev-clean.jsonl").read_bytes()
        assert run_main(librispeech, *args, "--limit", "1") == 0

        rows = read_list(home / "samples/1/dev-clean.jsonl")
        assert [row.id for row in rows] == ["103-1240-00001"]
        assert (home / "dev-clean.jsonl").read_bytes() == full

    def test_an_unknown_split_is_refused_before_anything_is_read(self):
        with pytest.raises(SystemExit):
            librispeech.parser().parse_args(["--splits", "train-960"])
