"""The whole path on a CPU: lists, batches, training, a dev score, a checkpoint, scoring."""

import json

import pytest

torch = pytest.importorskip("torch")

from tests.training.asr.support import run_main, write_audio
from training.asr import evaluate, transcribe
from training.asr.checkpoint import load_trained
from training.asr.corpus import read_list
from training.asr.normalise import Normaliser
from training.asr.prepare import librispeech
from training.asr.smoke import run_smoke
from training.asr.vocabulary import Vocabulary


@pytest.fixture(scope="module")
def smoke(tmp_path_factory):
    out = tmp_path_factory.mktemp("smoke")
    summary = run_smoke(out, steps=2, log=lambda line: None)
    return out, summary


class TestTheSmoke:
    def test_both_languages_train_and_score(self, smoke):
        _, summary = smoke

        assert set(summary) == {"en", "es"}
        for language in ("en", "es"):
            assert summary[language]["steps"] >= 1
            assert isinstance(summary[language]["test_wer"], float)
            assert len(summary[language]["hypotheses"]) == 3
            assert all(isinstance(text, str) for text in summary[language]["hypotheses"])

    def test_the_checkpoint_holds_weights_vocabulary_and_config(self, smoke):
        out, _ = smoke

        trained = load_trained(out / "en" / "best")

        assert (trained.language, trained.name) == ("en", "smoke-en")
        assert (out / "en" / "best" / "model.safetensors").is_file()
        assert len(trained.vocab) == trained.model.config.vocab_size

    def test_the_report_says_what_a_run_must_report(self, smoke):
        out, _ = smoke
        report = json.loads((out / "en" / "run.json").read_text())

        assert report["device"] == "cpu"
        assert report["gpu_hours"] is None
        assert report["precision"] == "fp32"
        assert report["optimizer_steps"] >= 1
        assert report["train_seconds"] > 0
        assert report["train_utterances"] == 24
        assert {"torch", "transformers", "python"} <= set(report)


@pytest.mark.network
def test_the_pretrained_smoke_loads_both_pinned_checkpoints(tmp_path):
    out = tmp_path / "smoke"

    summary = run_smoke(out, steps=1, pretrained=True, log=lambda line: None)

    trained = load_trained(out / "en" / "best")
    report = json.loads((out / "en" / "run.json").read_text())
    assert report["init"]["checkpoint"] == "facebook/wav2vec2-base-960h"
    assert len(trained.vocab) == 32
    assert trained.vocab.encode("HELLO") == [11, 5, 15, 15, 8]

    spanish = load_trained(out / "es" / "best")
    report = json.loads((out / "es" / "run.json").read_text())
    assert report["init"] == {
        "mode": "pretrained",
        "checkpoint": "facebook/wav2vec2-base",
        "revision": "0b5b8e868dd84f03fd87d01f9c4ff0f080fecfe8",
    }
    assert summary["es"]["steps"] == 1
    normalise = Normaliser("es")
    texts = [normalise(row.text) for row in read_list(out / "data/es/train.jsonl")]
    assert spanish.vocab == Vocabulary.from_text(texts)
    assert "á" in spanish.vocab.symbols
    assert all(spanish.vocab.unk not in spanish.vocab.encode(text) for text in texts)
    assert spanish.model.lm_head.out_features == len(spanish.vocab)


class TestEvaluateMain:
    def arguments(self, out, tmp_path):
        return [
            "--checkpoint",
            str(out / "en" / "best"),
            "--list",
            f"smoke test={out / 'data' / 'en' / 'test.jsonl'}",
            "--root",
            str(out / "data"),
            "--device",
            "cpu",
            "--out",
            str(tmp_path),
        ]

    def test_a_score_file_and_its_hypotheses_are_written(self, smoke, tmp_path, capsys):
        out, _ = smoke

        assert evaluate.main(self.arguments(out, tmp_path)) == 0

        summary = json.loads((tmp_path / "smoke-test-wer.json").read_text())
        assert summary["name"] == "smoke test"
        assert summary["utterances"] == 6
        assert {"substitutions", "deletions", "insertions", "words", "wer"} <= set(summary)
        assert {"normalisation", "decoding", "checkpoint", "limit"} <= set(summary)
        assert len((tmp_path / "smoke-test-hyps.jsonl").read_text().splitlines()) == 6
        assert capsys.readouterr().out.startswith("WER ")

    def test_sample_preparation_preserves_full_split_score(self, smoke, tmp_path):
        out, _ = smoke
        chapter = tmp_path / "librispeech/LibriSpeech/test-clean/1/2"
        for utterance in ("1-2-001", "1-2-002"):
            write_audio(chapter / f"{utterance}.flac", 1.0)
        (chapter / "1-2.trans.txt").write_text("1-2-001 HELLO WORLD\n1-2-002 GOOD TO SEE\n")
        prepare = ("--root", tmp_path, "--splits", "test-clean")
        assert run_main(librispeech, *prepare) == 0

        def full_score():
            assert (
                run_main(
                    evaluate,
                    "--root",
                    tmp_path,
                    "--checkpoint",
                    out / "en/best",
                    "--list",
                    "test-clean=librispeech/test-clean.jsonl",
                    "--out",
                    tmp_path,
                    "--device",
                    "cpu",
                )
                == 0
            )
            summary = json.loads((tmp_path / "test-clean-wer.json").read_text())
            assert (summary["limit"], summary["utterances"], summary["words"]) == (None, 2, 5)
            return summary["wer"], (tmp_path / "test-clean-hyps.jsonl").read_bytes()

        before = full_score()
        assert run_main(librispeech, *prepare, "--limit", "1") == 0
        assert full_score() == before

    def test_a_list_without_a_name_is_refused(self, smoke, capsys):
        out, _ = smoke

        code = evaluate.main(
            ["--checkpoint", str(out / "en" / "best"), "--list", "en/test.jsonl", "--device", "cpu"]
        )

        assert code == 2
        assert "NAME=FILE" in capsys.readouterr().err


class TestTranscribeMain:
    def test_audio_files_give_one_line_each(self, smoke, capsys):
        out, _ = smoke
        files = sorted((out / "data" / "en" / "test").glob("test-00[012].wav"))

        code = transcribe.main(
            ["--checkpoint", str(out / "en" / "best"), "--device", "cpu", *(str(f) for f in files)]
        )

        assert code == 0
        lines = capsys.readouterr().out.splitlines()
        assert [line.split("\t")[0] for line in lines] == [f.stem for f in files]
        assert all(len(line.split("\t")) == 3 for line in lines)

    def test_a_list_is_transcribed_into_a_file(self, smoke, tmp_path):
        out, _ = smoke
        target = tmp_path / "test.tsv"

        code = transcribe.main(
            [
                "--checkpoint",
                str(out / "en" / "best"),
                "--device",
                "cpu",
                "--list",
                "en/test.jsonl",
                "--root",
                str(out / "data"),
                "--out",
                str(target),
            ]
        )

        assert code == 0
        rows = [line.split("\t") for line in target.read_text().splitlines()]
        assert [row[0] for row in rows] == [f"test-{number:03d}" for number in range(6)]
        assert all(len(row) == 3 for row in rows)

    def test_nothing_to_transcribe_is_refused(self, smoke):
        out, _ = smoke

        with pytest.raises(SystemExit):
            transcribe.main(["--checkpoint", str(out / "en" / "best"), "--device", "cpu"])
