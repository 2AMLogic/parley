"""Training settings: the learning-rate schedule, the lists a config names, the precision."""

import json
from dataclasses import replace

import pytest
import yaml

torch = pytest.importorskip("torch")
from transformers import Wav2Vec2Config, Wav2Vec2ForPreTraining

from tests.sources.support import dump, write_register
from tests.training.asr.support import (
    CHECKPOINT,
    REVISION,
    config_data,
    write_audio,
    write_config,
)
from tests.training.asr.test_config import register_data
from training.asr import train
from training.asr.checkpoint import CONFIG_FILE, VOCAB_FILE
from training.asr.config import InitConfig, ModelConfig, load_config
from training.asr.corpus import Utterance, write_list


def files(directory):
    """Every file under ``directory`` with its bytes: what a refused run must leave as it was."""
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def pretrained_start(tmp_path):
    checkpoint = tmp_path / "pretrained"
    Wav2Vec2ForPreTraining(
        Wav2Vec2Config(
            hidden_size=16, num_hidden_layers=1, num_attention_heads=2, intermediate_size=32
        )
    ).save_pretrained(checkpoint)
    return InitConfig("pretrained", "ckpt-accepted", str(checkpoint), REVISION)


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
    def data(self, root, train_text="THE CAT"):
        for split, count in (("train", 6), ("dev", 2)):
            rows = []
            for number in range(count):
                write_audio(root / f"en/{split}-{number}.wav", 0.5, seed=number)
                text = train_text if split == "train" else "THE CAT"
                rows.append(
                    Utterance(f"{split}-{number}", f"en/{split}-{number}.wav", text, 0.5, "S1")
                )
            write_list(root / f"en/{split}.jsonl", rows)

    def retranscribe(self, root, text):
        """Correct every training transcript to ``text``; the audio stays as it is."""
        rows = train.read_lists(root, ("en/train.jsonl",))
        write_list(root / "en/train.jsonl", [replace(row, text=text) for row in rows])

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

    @pytest.mark.parametrize("text", ["AB" * 12, "AAB" * 6])
    def test_an_exact_ctc_alignment_can_train(self, tmp_path, text):
        write_register(tmp_path, dump(register_data()))
        root = tmp_path / "data"
        self.data(root, train_text=text)  # Both alignments fill all 24 unpadded frames.
        config = load_config(self.scratch_config(tmp_path))
        out = tmp_path / "run"

        report = train.train(
            config, root=root, out=out, device_name="cpu", workers=0, cpu_threads=1
        )

        assert report["dropped"]["labels_do_not_fit"] == 0
        assert report["optimizer_steps"] == 1
        assert (out / "best/model.safetensors").is_file()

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

    @pytest.mark.parametrize(
        ("accumulation", "epochs", "cap", "legacy"),
        [(1, 1, 1, False), (2, 1, 1, False), (1, 2, 4, False), (1, 1, 1, True)],
    )
    def test_resuming_a_capped_run_finishes_the_remaining_batches(
        self, tmp_path, monkeypatch, accumulation, epochs, cap, legacy
    ):
        write_register(tmp_path, dump(register_data()))
        root = tmp_path / "data"
        self.data(root)
        config = load_config(self.scratch_config(tmp_path))
        config = replace(
            config,
            train=replace(
                config.train, batch_seconds=1.0, grad_accumulation_steps=accumulation, epochs=epochs
            ),
        )
        out = tmp_path / "runs" / "x"
        seen = []
        getitem = train.UtteranceDataset.__getitem__

        def record_item(dataset, index):
            row = dataset.utterances[index]
            if row.id.startswith("train-"):
                seen.append(row.id)
            return getitem(dataset, index)

        monkeypatch.setattr(train.UtteranceDataset, "__getitem__", record_item)
        settings = dict(root=root, out=out, device_name="cpu", workers=0, cpu_threads=1)

        first = train.train(config, max_steps=cap, **settings)
        assert first["optimizer_steps"] == cap
        assert len(seen) == 2 * accumulation * cap
        saved = torch.load(out / train.LAST_FILE, weights_only=False)
        assert saved["optimizer"]["param_groups"][0]["lr"] > 0
        if legacy:
            # Older capped checkpoints claimed the epoch was complete and ended at zero LR. They
            # named neither their starting weights nor their vocabulary: the checkpoint saved
            # beside them does.
            saved.pop("init")
            saved.pop("vocab")
            saved.pop("next_batch")
            saved["epoch"] += 1
            saved["optimizer"]["param_groups"][0]["lr"] = 0.0
            saved["scheduler"]["_last_lr"] = [0.0]
            torch.save(saved, out / train.LAST_FILE)

        final = train.train(config, resume=True, **settings)
        assert final["optimizer_steps"] == (3 if accumulation == 1 else 2) * epochs
        expected = [
            f"train-{index}"
            for epoch in range(epochs)
            for batch in train.training_batches(
                train.read_lists(root, config.data.train),
                seed=config.train.seed + epoch,
                batch_seconds=config.train.batch_seconds,
            )
            for index in batch
        ]
        assert seen == expected

    def test_resuming_at_the_same_cap_does_not_update_or_score(self, tmp_path, monkeypatch):
        write_register(tmp_path, dump(register_data()))
        root = tmp_path / "data"
        self.data(root)
        config = load_config(self.scratch_config(tmp_path))
        config = replace(config, train=replace(config.train, batch_seconds=1.0, epochs=2))
        out = tmp_path / "runs" / "x"
        settings = dict(root=root, out=out, device_name="cpu", workers=0, cpu_threads=1)

        train.train(config, max_steps=1, **settings)
        original_checkpoint = (out / train.LAST_FILE).stat().st_mtime_ns

        def fail(*args, **kwargs):
            pytest.fail("a run already at its step cap must not train or score")

        monkeypatch.setattr(train.UtteranceDataset, "__getitem__", fail)
        monkeypatch.setattr(train, "score", fail)
        report = train.train(config, resume=True, max_steps=1, **settings)
        assert report["optimizer_steps"] == 1
        assert (out / train.LAST_FILE).stat().st_mtime_ns == original_checkpoint

    @pytest.mark.parametrize("recorded_in", [train.LAST_FILE, f"checkpoint/{CONFIG_FILE}"])
    def test_a_run_from_random_weights_does_not_resume_from_a_checkpoint(
        self, tmp_path, monkeypatch, recorded_in
    ):
        write_register(tmp_path, dump(register_data()))
        root = tmp_path / "data"
        self.data(root)
        scratch = load_config(self.scratch_config(tmp_path))
        scratch = replace(scratch, train=replace(scratch.train, batch_seconds=1.0))
        out = tmp_path / "runs" / "x"
        settings = dict(root=root, out=out, device_name="cpu", workers=0, cpu_threads=1)
        train.train(scratch, max_steps=1, **settings)
        if recorded_in != train.LAST_FILE:
            # A run made before last.pt named its starting weights and its vocabulary.
            saved = torch.load(out / train.LAST_FILE, weights_only=False)
            del saved["init"], saved["vocab"]
            torch.save(saved, out / train.LAST_FILE)
        before = files(out)

        def fail(*args, **kwargs):
            pytest.fail("a refused resume must not build a model")

        monkeypatch.setattr(train.models, "build", fail)
        # The same run name, upgraded to start from the accepted checkpoint.
        upgraded = replace(
            scratch, init=InitConfig("pretrained", "ckpt-accepted", CHECKPOINT, REVISION)
        )
        with pytest.raises(ValueError, match="random weights.*fresh run") as refusal:
            train.train(upgraded, resume=True, max_steps=2, **settings)

        assert f"{CHECKPOINT} at revision {REVISION}" in str(refusal.value)
        assert files(out) == before
        # A fresh upgraded run that stopped before saving a state has rewritten the config copy.
        (out / train.CONFIG_COPY).write_text(yaml.safe_dump(upgraded.to_dict()))
        with pytest.raises(ValueError, match="random weights.*fresh run"):
            train.train(upgraded, resume=True, max_steps=2, **settings)

    def test_interrupted_fresh_save_cannot_relabel_a_legacy_state(
        self, tmp_path, pretrained_start, monkeypatch
    ):
        write_register(tmp_path, dump(register_data()))
        root = tmp_path / "data"
        self.data(root)
        scratch = load_config(self.scratch_config(tmp_path))
        scratch = replace(scratch, train=replace(scratch.train, batch_seconds=1.0))
        out = tmp_path / "run"
        settings = dict(root=root, out=out, device_name="cpu", workers=0, cpu_threads=1)

        train.train(scratch, max_steps=1, **settings)
        last = out / train.LAST_FILE
        legacy = torch.load(last, weights_only=False)
        del legacy["init"], legacy["vocab"]
        torch.save(legacy, last)
        old_state = last.read_bytes()
        upgraded = replace(scratch, init=pretrained_start, model=ModelConfig())

        save = torch.save

        def interrupt(state, path, *args, **kwargs):
            if path == last:
                raise InterruptedError("stopped before replacing last.pt")
            return save(state, path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(torch, "save", interrupt)
            with pytest.raises(InterruptedError, match="before replacing last.pt"):
                train.train(upgraded, max_steps=1, **settings)
        assert last.read_bytes() == old_state
        checkpoint_config = yaml.safe_load((out / "checkpoint" / CONFIG_FILE).read_text())
        assert checkpoint_config["init"] == upgraded.to_dict()["init"]
        before = files(out)
        with pytest.raises(ValueError, match="fresh run"):
            train.train(upgraded, resume=True, max_steps=2, **settings)
        assert files(out) == before

    def test_a_run_from_a_checkpoint_resumes_only_from_the_same_one(
        self, tmp_path, pretrained_start
    ):
        write_register(tmp_path, dump(register_data()))
        root = tmp_path / "data"
        self.data(root)
        config = load_config(self.scratch_config(tmp_path))
        start = pretrained_start
        config = replace(
            config,
            init=start,
            model=ModelConfig(),
            train=replace(config.train, batch_seconds=1.0),
        )
        out = tmp_path / "runs" / "x"
        settings = dict(root=root, out=out, device_name="cpu", workers=0, cpu_threads=1)

        first = train.train(config, max_steps=1, **settings)
        before = files(out)
        for other in (
            InitConfig("scratch"),
            replace(start, checkpoint=str(tmp_path / "another")),
            replace(start, revision="1" * 40),
        ):
            with pytest.raises(ValueError, match="fresh run"):
                train.train(replace(config, init=other), resume=True, **settings)
            assert files(out) == before
        final = train.train(config, resume=True, **settings)

        recorded = {"mode": "pretrained", "checkpoint": start.checkpoint, "revision": REVISION}
        assert first["init"] == final["init"] == recorded
        assert torch.load(out / train.LAST_FILE, weights_only=False)["init"] == recorded
        assert (first["optimizer_steps"], final["optimizer_steps"]) == (1, 3)

    @pytest.mark.parametrize(
        ("start", "unrecorded"),
        [
            pytest.param("scratch", (), id="scratch"),
            pytest.param("pretrained", (), id="pretrained"),
            pytest.param("scratch", ("init", "vocab"), id="scratch-older-state"),
            pytest.param("pretrained", ("vocab",), id="pretrained-state-without-vocabulary"),
        ],
    )
    def test_a_changed_alphabet_does_not_resume(
        self, tmp_path, pretrained_start, start, unrecorded
    ):
        write_register(tmp_path, dump(register_data()))
        root = tmp_path / "data"
        self.data(root)
        config = load_config(self.scratch_config(tmp_path))
        config = replace(config, train=replace(config.train, batch_seconds=1.0))
        if start == "pretrained":
            config = replace(config, init=pretrained_start, model=ModelConfig())
        out = tmp_path / "run"
        settings = dict(root=root, out=out, device_name="cpu", workers=0, cpu_threads=1)
        symbols = ["<blank>", "<unk>", "|", "A", "C", "E", "H", "T"]

        train.train(config, max_steps=1, **settings)
        saved = torch.load(out / train.LAST_FILE, weights_only=False)
        assert saved["vocab"] == symbols
        if unrecorded:
            # An older state: the checkpoint saved beside it holds what it does not name.
            for record in unrecorded:
                del saved[record]
            torch.save(saved, out / train.LAST_FILE)
        before = files(out)

        # THE CUT keeps the size of the alphabet: C, E, H and T would each take the row before.
        for corrected, changes in (
            ("THE CUT", ("no longer in it: A", "new in it: U")),
            ("THE CAB", ("new in it: B",)),
            ("THE HAT", ("no longer in it: C",)),
        ):
            self.retranscribe(root, corrected)
            with pytest.raises(ValueError, match="vocabulary.*fresh run") as refusal:
                train.train(config, resume=True, **settings)
            for change in changes:
                assert change in str(refusal.value)
            assert files(out) == before

        # A correction inside the same alphabet leaves every output row its symbol.
        self.retranscribe(root, "HAT ETC")
        final = train.train(config, resume=True, **settings)

        assert final["optimizer_steps"] == 3
        assert torch.load(out / train.LAST_FILE, weights_only=False)["vocab"] == symbols
        for directory in ("checkpoint", "best"):
            assert json.loads((out / directory / VOCAB_FILE).read_text())["symbols"] == symbols

    @pytest.mark.parametrize("lost", [CONFIG_FILE, VOCAB_FILE])
    def test_a_state_missing_a_record_does_not_resume(self, tmp_path, lost):
        write_register(tmp_path, dump(register_data()))
        root = tmp_path / "data"
        self.data(root)
        config = load_config(self.scratch_config(tmp_path))
        config = replace(config, train=replace(config.train, batch_seconds=1.0))
        out = tmp_path / "runs" / "x"
        settings = dict(root=root, out=out, device_name="cpu", workers=0, cpu_threads=1)
        train.train(config, max_steps=1, **settings)
        saved = torch.load(out / train.LAST_FILE, weights_only=False)
        del saved["init"], saved["vocab"]
        torch.save(saved, out / train.LAST_FILE)
        (out / "checkpoint" / lost).unlink()
        before = files(out)

        with pytest.raises(ValueError, match="no record.*fresh run"):
            train.train(config, resume=True, **settings)

        assert files(out) == before

    @pytest.mark.parametrize(
        ("filtered_by", "counts"),
        [
            ("length", "by_length=6, no_transcript=0, labels_do_not_fit=0"),
            ("empty", "by_length=0, no_transcript=6, labels_do_not_fit=0"),
            ("repeats", "by_length=0, no_transcript=0, labels_do_not_fit=6"),
            ("unfittable", "by_length=0, no_transcript=0, labels_do_not_fit=6"),
        ],
    )
    def test_empty_training_set_is_refused(self, tmp_path, monkeypatch, filtered_by, counts):
        write_register(tmp_path, dump(register_data()))
        root = tmp_path / "data"
        self.data(root)
        config = load_config(self.scratch_config(tmp_path))
        out = tmp_path / "runs" / "x"
        if filtered_by == "length":
            config = replace(config, data=replace(config.data, min_seconds=0.75))
        else:
            path = root / "en/train.jsonl"
            text = {
                "empty": "...",
                "repeats": "BOOKKEEPER BOOKKEEPER",
                "unfittable": "THE CAT " * 20,
            }[filtered_by]
            write_list(
                path,
                [replace(row, text=text) for row in train.read_lists(root, ("en/train.jsonl",))],
            )

        def fail(*args, **kwargs):
            pytest.fail("an empty training set must not be scored or saved")

        monkeypatch.setattr(train, "score", fail)
        monkeypatch.setattr(train, "save_trained", fail)
        with pytest.raises(ValueError, match=counts):
            train.train(config, root=root, out=out, device_name="cpu", workers=0, cpu_threads=1)
        assert not (out / "best").exists()
        assert not (out / train.LAST_FILE).exists()

    def test_a_config_naming_an_unaccepted_source_does_not_train(self, tmp_path):
        write_register(tmp_path, dump(register_data()))
        data = config_data(sources=["ckpt-pending", "librispeech"])
        config = write_config(tmp_path / "training" / "configs", data)

        with pytest.raises(ValueError, match="pending"):
            train.main(["--config", str(config), "--device", "cpu"])
