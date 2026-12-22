"""A training config names its model, every source it draws on, its data and its settings."""

from pathlib import Path

import pytest

from sources.check import check
from sources.register import parse_register
from tests.sources.support import ACCEPTED, PENDING, REJECTED, dump, record, write_register
from tests.training.asr.support import REVISION, config_data, write_config
from training.asr.config import ConfigError, InitConfig, load_config

CONFIGS = Path(__file__).resolve().parents[3] / "training/asr/configs"


@pytest.mark.parametrize("path", sorted(CONFIGS.glob("*.yml")), ids=lambda path: path.name)
def test_committed_asr_config_loads(path):
    config = load_config(path)
    if path.name == "es-base.yml":
        assert config.init == InitConfig(
            "pretrained",
            "wav2vec2-base",
            "facebook/wav2vec2-base",
            "0b5b8e868dd84f03fd87d01f9c4ff0f080fecfe8",
        )


def register_data():
    data = {"version": 1, "sources": {}}
    for status in ("accepted", "pending", "rejected"):
        data["sources"][f"ckpt-{status}"] = record(
            status,
            name=f"Checkpoint {status}",
            kind="model",
            version=f"Hugging Face Hub revision {REVISION}",
            url="https://example.org/facebook/wav2vec2-base",
            licence="Apache-2.0",
        )
    data["sources"][ACCEPTED] = record("accepted")
    data["sources"][PENDING] = record("pending")
    data["sources"][REJECTED] = record("rejected")
    return data


def register():
    return parse_register(register_data())


class TestLoading:
    def test_a_valid_config_loads_with_its_fields(self, tmp_path):
        path = write_config(tmp_path, config_data())

        config = load_config(path, register())

        assert config.name == "asr-en-base"
        assert config.language == "en"
        assert config.init == InitConfig(
            mode="pretrained",
            source="ckpt-accepted",
            checkpoint="facebook/wav2vec2-base",
            revision="0" * 40,
        )
        assert config.sources == ("ckpt-accepted", ACCEPTED)
        assert config.data.train == ("librispeech/en/train.jsonl",)
        assert config.data.max_seconds == 30.0
        assert config.train.epochs == 3

    def test_an_unknown_field_is_refused(self, tmp_path):
        data = config_data()
        data["epochs"] = 3

        with pytest.raises(ValueError, match="epochs"):
            load_config(write_config(tmp_path, data), register())

    def test_a_repeated_key_is_refused(self, tmp_path):
        text = "name: a\nname: b\n" + dump(config_data()).replace("name: asr-en-base\n", "")

        with pytest.raises(ValueError, match="duplicate key"):
            load_config(write_config(tmp_path, text), register())

    def test_a_language_without_a_normaliser_is_refused(self, tmp_path):
        data = config_data(language="fr")

        with pytest.raises(ValueError, match="fr"):
            load_config(write_config(tmp_path, data), register())

    def test_two_documents_are_refused(self, tmp_path):
        text = dump(config_data()) + "---\n" + dump(config_data())

        with pytest.raises(ValueError, match="one YAML document"):
            load_config(write_config(tmp_path, text), register())


class TestSources:
    def test_a_source_the_register_does_not_accept_is_refused(self, tmp_path):
        for source, word in (
            (PENDING, "pending"),
            (REJECTED, "rejected"),
            ("fleurs", "not listed"),
        ):
            data = config_data(sources=[ACCEPTED, source])

            with pytest.raises(ValueError, match=word):
                load_config(write_config(tmp_path, data), register())

    def test_a_source_that_is_not_text_is_refused(self, tmp_path):
        data = config_data(sources=[ACCEPTED, 3])

        with pytest.raises(ValueError, match="text"):
            load_config(write_config(tmp_path, data), register())

    @pytest.mark.parametrize(
        ("source", "reason"),
        [
            (
                PENDING,
                f"'{PENDING}' is pending in sources.yml, not accepted: it needs an operator ruling",
            ),
            (REJECTED, f"'{REJECTED}' is rejected in sources.yml: Non-commercial licence."),
            ("fleurs", "'fleurs' is not listed in sources.yml"),
        ],
    )
    def test_the_loader_refuses_what_the_gate_refuses_for_the_same_reason(
        self, tmp_path, source, reason
    ):
        write_register(tmp_path, text=dump(register_data()))
        relative = Path("training/asr/model.yml")
        path = write_config(tmp_path / relative.parent, config_data(sources=[ACCEPTED, source]))

        assert check(tmp_path).problems == [f"{relative}: $.sources[1]: {reason}"]

        with pytest.raises(ConfigError) as refused:
            load_config(path)

        assert str(refused.value) == f"{path}: {reason}"

    @pytest.mark.parametrize("padding", ["", "  "], ids=["exact", "padded"])
    def test_the_loader_accepts_what_the_gate_accepts_and_returns_the_trimmed_id(
        self, tmp_path, padding
    ):
        write_register(tmp_path, text=dump(register_data()))
        relative = Path("training/asr/model.yml")
        path = write_config(
            tmp_path / relative.parent,
            config_data(sources=["ckpt-accepted", f"{padding}{ACCEPTED}{padding}"]),
        )

        assert check(tmp_path).problems == []
        assert load_config(path).sources == ("ckpt-accepted", ACCEPTED)

    def test_the_starting_point_must_also_be_listed_as_a_source(self, tmp_path):
        data = config_data(sources=[ACCEPTED])

        with pytest.raises(ValueError, match="ckpt-accepted"):
            load_config(write_config(tmp_path, data), register())

    def test_the_register_record_must_be_a_model(self, tmp_path):
        data = config_data(init={"mode": "pretrained", "source": ACCEPTED, **config_data()["init"]})
        data["init"]["source"] = ACCEPTED

        with pytest.raises(ValueError, match="dataset"):
            load_config(write_config(tmp_path, data), register())

    def test_the_record_must_name_the_checkpoint(self, tmp_path):
        data = config_data()
        data["init"]["checkpoint"] = "someone/other-model"

        with pytest.raises(ValueError, match="someone/other-model"):
            load_config(write_config(tmp_path, data), register())

    def test_a_checkpoint_name_prefix_is_not_the_registered_model(self, tmp_path):
        data = config_data()
        data["init"]["checkpoint"] = "facebook/wav2vec2"

        with pytest.raises(ValueError, match="checkpoint|does not name"):
            load_config(write_config(tmp_path, data), register())

    def test_the_revision_must_match_the_registered_model(self, tmp_path):
        data = config_data()
        data["init"]["revision"] = "1" * 40

        with pytest.raises(ValueError, match="revision"):
            load_config(write_config(tmp_path, data), register())


class TestInit:
    def test_a_pretrained_start_needs_a_pinned_revision(self, tmp_path):
        data = config_data()
        del data["init"]["revision"]

        with pytest.raises(ValueError, match="revision"):
            load_config(write_config(tmp_path, data), register())

    def test_a_revision_is_a_full_commit_hash(self, tmp_path):
        data = config_data()
        data["init"]["revision"] = "main"

        with pytest.raises(ValueError, match="40"):
            load_config(write_config(tmp_path, data), register())

    def test_an_unknown_mode_is_refused(self, tmp_path):
        data = config_data(init={"mode": "pretrainedish"})

        with pytest.raises(ValueError, match="pretrainedish"):
            load_config(write_config(tmp_path, data), register())

    def test_a_scratch_model_takes_the_base_architecture_by_default(self, tmp_path):
        config = load_config(
            write_config(tmp_path, config_data(init={"mode": "scratch"})), register()
        )

        assert config.init == InitConfig(mode="scratch")
        assert config.model.hidden_size == 768
        assert config.model.num_hidden_layers == 12

    def test_a_scratch_model_may_shrink(self, tmp_path):
        data = config_data(init={"mode": "scratch"})
        data["model"] = {"hidden_size": 32, "num_hidden_layers": 2, "num_attention_heads": 2}

        config = load_config(write_config(tmp_path, data), register())

        assert (config.model.hidden_size, config.model.num_hidden_layers) == (32, 2)

    def test_a_pretrained_model_takes_its_architecture_from_the_checkpoint(self, tmp_path):
        data = config_data()
        data["model"] = {"hidden_size": 32}

        with pytest.raises(ValueError, match="model"):
            load_config(write_config(tmp_path, data), register())


class TestNumbers:
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("epochs", 0),
            ("learning_rate", -1.0),
            ("warmup_ratio", 1.5),
            ("batch_seconds", 0),
            ("grad_accumulation_steps", 1.5),
            ("mask_time_prob", 2),
        ],
    )
    def test_a_setting_out_of_range_is_refused(self, tmp_path, field, value):
        data = config_data()
        data["train"][field] = value

        with pytest.raises(ValueError, match=field):
            load_config(write_config(tmp_path, data), register())

    def test_an_utterance_longer_than_a_batch_is_refused(self, tmp_path):
        data = config_data()
        data["data"]["max_seconds"] = 200.0

        with pytest.raises(ValueError, match="max_seconds"):
            load_config(write_config(tmp_path, data), register())

    def test_min_seconds_above_max_seconds_is_refused(self, tmp_path):
        data = config_data()
        data["data"]["min_seconds"] = 40.0

        with pytest.raises(ValueError, match="min_seconds"):
            load_config(write_config(tmp_path, data), register())

    def test_the_sample_rate_is_16000(self, tmp_path):
        data = config_data()
        data["data"]["sample_rate"] = 8000

        with pytest.raises(ValueError, match="16000"):
            load_config(write_config(tmp_path, data), register())


class TestFindingTheRegister:
    def test_the_register_is_found_above_the_config(self, tmp_path):
        write_register(tmp_path, dump(register_data()))
        path = write_config(tmp_path / "training" / "asr" / "configs", config_data())

        config = load_config(path)

        assert config.sources == ("ckpt-accepted", ACCEPTED)

    def test_a_missing_register_is_refused(self, tmp_path):
        path = write_config(tmp_path / "a" / "b", config_data())

        with pytest.raises(ValueError, match="sources.yml"):
            load_config(path)
