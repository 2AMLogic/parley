"""Training settings: the learning-rate schedule, the lists a config names, the precision."""

import json
from dataclasses import replace

import pytest

torch = pytest.importorskip("torch")

from tests.sources.support import dump, write_register
from tests.training.asr.support import config_data, write_audio, write_config
from tests.training.asr.test_config import register_data
from training.asr import train
from training.asr.config import load_config
from training.asr.corpus import Utterance, write_list


class TestSchedule:
    def test_the_rate_rises_in_the_warmup_then_falls_to_zero(self):
        factor = train.schedule(10, 2)

        assert factor(0) == pytest.approx(0.5)
        assert factor(1) == pytest.approx(1.0)
        assert factor(2) == pytest.approx(1.0)
        assert factor(6) == pytest.approx(0.5)
        assert factor(9) == pytest.approx(0.125)
        assert factor(10) == pytest.approx(0.0)

    def test_without_a_warmup_the_rate_starts_at_its_peak(self):
        factor = train.schedule(4, 0)

        assert factor(0) == pytest.approx(1.0)
        assert factor(3) == pytest.approx(0.25)

    def test_a_warmup_covering_the_whole_run_still_ends_at_zero(self):
        factor = train.schedule(1, 1)

        assert factor(0) == pytest.approx(1.0)
        assert factor(1) == pytest.approx(0.0)


class TestReadLists:
    def test_lists_are_read_in_the_order_named(self, tmp_path):
        write_list(tmp_path / "a.jsonl", [Utterance("a1", "a1.wav", "x", 1.0, "S")])
        write_list(tmp_path / "b.jsonl", [Utterance("b1", "b1.wav", "y", 1.0, "S")])

        rows = train.read_lists(tmp_path, ("a.jsonl", "b.jsonl"))

        assert [row.id for row in rows] == ["a1", "b1"]

    def test_an_empty_list_is_refused(self, tmp_path):
        write_list(tmp_path / "a.jsonl", [])

        with pytest.raises(ValueError, match="no utterances"):
            train.read_lists(tmp_path, ("a.jsonl",))


class TestPrecision:
    def test_the_cpu_always_runs_fp32(self):
        assert train.precision_for("auto", torch.device("cpu")) == "fp32"
        assert train.precision_for("bf16", torch.device("cpu")) == "fp32"


class TestMain:
    def data(self, root):
        for split, count in (("train", 6), ("dev", 2)):
            rows = []
            for number in range(count):
                write_audio(root / f"en/{split}-{number}.wav", 0.5, seed=number)
                rows.append(
                    Utterance(f"{split}-{number}", f"en/{split}-{number}.wav", "THE CAT", 0.5, "S1")
                )
            write_list(root / f"en/{split}.jsonl", rows)

    def scratch_config(self, directory):
        data = config_data(
            init={"mode": "scratch"},
            sources=["librispeech"],
            data={
                "train": ["en/train.jsonl"],
                "dev": ["en/dev.jsonl"],
                "min_seconds": 0.1,
                "max_seconds": 2.0,
            },
            model={
                "hidden_size": 16,
                "num_hidden_layers": 1,
                "num_attention_heads": 2,
                "intermediate_size": 32,
            },
            train={"epochs": 1, "learning_rate": 1.0e-3, "batch_seconds": 4.0, "warmup_ratio": 0.0},
        )
        return write_config(directory / "training" / "configs", data)

    def test_a_config_trains_from_the_command_line(self, tmp_path):
        write_register(tmp_path, dump(register_data()))
        root = tmp_path / "data"
        self.data(root)
        config = self.scratch_config(tmp_path)

        code = train.main(
            [
                "--config",
                str(config),
                "--root",
                str(root),
                "--out",
                str(tmp_path / "runs" / "x"),
                "--device",
                "cpu",
                "--cpu-threads",
                "1",
                "--workers",
                "0",
            ]
        )

        assert code == 0
        report = json.loads((tmp_path / "runs" / "x" / "run.json").read_text())
        assert report["optimizer_steps"] == 1
        assert report["train_utterances"] == 6
        assert (tmp_path / "runs" / "x" / "best" / "vocab.json").is_file()

    def test_the_logged_loss_is_the_mean_over_the_micro_batches(self, tmp_path, monkeypatch):
        write_register(tmp_path, dump(register_data()))
        root = tmp_path / "data"
        self.data(root)
        config = load_config(self.scratch_config(tmp_path))
        config = replace(config, train=replace(config.train, batch_seconds=1.0))
        losses = []
        build = train.models.build

        def recording_build(*args, **kwargs):
            model, vocab = build(*args, **kwargs)
            model.register_forward_hook(
                lambda module, inputs, output: (
                    losses.append(output.loss.item()) if module.training else None
                ),
            )
            return model, vocab

        monkeypatch.setattr(train.models, "build", recording_build)
        lines = []

        train.train(
            config,
            root=root,
            out=tmp_path / "runs" / "x",
            device_name="cpu",
            workers=0,
            cpu_threads=1,
            log=lines.append,
        )

        assert len(losses) > 1
        logged = [line for line in lines if " loss " in line]
        assert float(logged[-1].split(" loss ")[1].split()[0]) == pytest.approx(
            sum(losses) / len(losses), abs=1e-3
        )

    def test_a_config_naming_an_unaccepted_source_does_not_train(self, tmp_path):
        write_register(tmp_path, dump(register_data()))
        data = config_data(sources=["ckpt-pending", "librispeech"])
        config = write_config(tmp_path / "training" / "configs", data)

        with pytest.raises(ValueError, match="pending"):
            train.main(["--config", str(config), "--device", "cpu"])
