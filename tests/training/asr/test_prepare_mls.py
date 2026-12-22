"""Multilingual LibriSpeech: one utterance list per split of one language."""

import pytest

from tests.training.asr.support import audio_bytes, make_archive, run_main, write_audio
from training.asr.corpus import read_list
from training.asr.prepare import common, mls

SPLIT = "mls_spanish_opus/dev"
FIRST = "3796_2162_000001\ty á los hijos de los extranjeros\n"
SECOND = "133_1378_000009\tno hay casa sin su ataúd\n"


class TestCollect:
    def test_every_transcript_line_becomes_an_utterance(self, tmp_path):
        write_audio(tmp_path / SPLIT / "audio" / "3796" / "2162" / "3796_2162_000001.opus", 4.0)
        write_audio(tmp_path / SPLIT / "audio" / "133" / "1378" / "133_1378_000009.opus", 1.0)
        (tmp_path / SPLIT / "transcripts.txt").write_text(FIRST + SECOND, encoding="utf-8")

        rows = mls.collect(tmp_path / SPLIT, tmp_path)

        assert [(row.id, row.speaker, row.text) for row in rows] == [
            ("3796_2162_000001", "3796", "y á los hijos de los extranjeros"),
            ("133_1378_000009", "133", "no hay casa sin su ataúd"),
        ]
        assert rows[0].audio == f"{SPLIT}/audio/3796/2162/3796_2162_000001.opus"
        assert rows[0].seconds == pytest.approx(4.0)

    def test_a_line_without_a_tab_is_an_error_naming_the_line(self, tmp_path):
        (tmp_path / SPLIT).mkdir(parents=True)
        (tmp_path / SPLIT / "transcripts.txt").write_text("3796_2162_000001 no tab\n")

        with pytest.raises(ValueError, match="line 1 has no tab"):
            mls.collect(tmp_path / SPLIT, tmp_path)

    def test_a_line_whose_audio_is_missing_is_an_error(self, tmp_path):
        (tmp_path / SPLIT).mkdir(parents=True)
        (tmp_path / SPLIT / "transcripts.txt").write_text(FIRST, encoding="utf-8")

        with pytest.raises(ValueError, match="3796_2162_000001"):
            mls.collect(tmp_path / SPLIT, tmp_path)

    def test_an_unpacked_split_is_required(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="dev"):
            mls.collect(tmp_path / SPLIT, tmp_path)


class TestMain:
    def test_an_unpacked_corpus_gives_three_lists(self, tmp_path, capsys):
        for split, utt in (
            ("train", "5_6_000000"),
            ("dev", "3796_2162_000001"),
            ("test", "9_1_000000"),
        ):
            audio = tmp_path / "data" / "mls" / f"mls_spanish_opus/{split}/audio/a/b/{utt}.opus"
            write_audio(audio, 2.0)
            (audio.parents[3] / "transcripts.txt").write_text(f"{utt}\ttexto\n", encoding="utf-8")

        code = run_main(mls, "--root", tmp_path / "data")

        assert code == 0
        for split in ("train", "dev", "test"):
            lists = read_list(tmp_path / "data" / f"mls/spanish/{split}.jsonl")
            assert [row.text for row in lists] == ["texto"]
        assert "train: 1 utterances, 0.0006 hours, 1 speakers" in capsys.readouterr().out

    def test_a_limit_keeps_the_first_utterances_of_a_split(self, tmp_path, capsys):
        audio = tmp_path / "data" / "mls" / f"{SPLIT}/audio/3796/2162/3796_2162_000001.opus"
        write_audio(audio, 2.0)
        write_audio(audio.with_name("133_1378_000009.opus"), 2.0)
        (audio.parents[3] / "transcripts.txt").write_text(FIRST + SECOND, encoding="utf-8")

        args = ("--root", tmp_path / "data", "--splits", "dev")
        home = tmp_path / "data/mls/spanish"
        assert run_main(mls, *args, "--limit", "1") == 0
        assert not (home / "dev.jsonl").exists()
        assert run_main(mls, *args) == 0
        full = (home / "dev.jsonl").read_bytes()
        assert run_main(mls, *args, "--limit", "1") == 0

        rows = read_list(home / "samples/1/dev.jsonl")
        assert [row.id for row in rows] == ["3796_2162_000001"]
        assert (home / "dev.jsonl").read_bytes() == full

    def test_retry_restores_audio_when_the_transcript_survived(self, tmp_path, monkeypatch):
        home = tmp_path / "mls"
        split = home / SPLIT
        split.mkdir(parents=True)
        (split / "transcripts.txt").write_text(FIRST)
        audio = f"{SPLIT}/audio/3796/2162/3796_2162_000001.opus"
        archive = make_archive(
            home / "archives/mls_spanish_opus.tar.gz",
            {f"{SPLIT}/transcripts.txt": FIRST.encode(), audio: audio_bytes(0.5, format="OGG")},
        )
        monkeypatch.setitem(mls.ARCHIVE_MD5, "spanish", common.md5_of(archive))

        assert run_main(mls, "--root", tmp_path, "--splits", "dev") == 0
        assert [row.id for row in read_list(home / "spanish/dev.jsonl")] == ["3796_2162_000001"]

    def test_a_partly_unpacked_corpus_asks_for_the_archive(self, tmp_path, capsys):
        audio = tmp_path / "data" / "mls" / "mls_spanish_opus/train/audio/a/b/5_6_000000.opus"
        write_audio(audio, 2.0)
        (audio.parents[3] / "transcripts.txt").write_text("5_6_000000\ttexto\n", encoding="utf-8")

        code = run_main(mls, "--root", tmp_path / "data")

        assert code == 2
        assert "--download" in capsys.readouterr().err

    def test_a_missing_archive_without_download_is_reported(self, tmp_path, capsys):
        code = run_main(mls, "--root", tmp_path / "data")

        assert code == 2
        assert "--download" in capsys.readouterr().err
