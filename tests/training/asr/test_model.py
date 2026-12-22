"""The model of a config: its size, its vocabulary and how it is set up to train."""

import pytest

torch = pytest.importorskip("torch")

from tests.training.asr.support import config_data, write_config
from tests.training.asr.test_config import register
from tests.training.asr.test_vocabulary import CHECKPOINT_SYMBOLS
from training.asr import model
from training.asr.config import InitConfig, ModelConfig, TrainConfig, load_config
from training.asr.vocabulary import Vocabulary


class TestVocabularyOfACheckpoint:
    def test_symbols_follow_the_checkpoint_ids(self):
        class Tokenizer:
            def __len__(self):
                return len(CHECKPOINT_SYMBOLS)

            def convert_ids_to_tokens(self, index):
                return CHECKPOINT_SYMBOLS[index]

        vocab = model.vocabulary_of(Tokenizer())

        assert vocab.symbols == CHECKPOINT_SYMBOLS
        assert (vocab.blank, vocab.unk, vocab.space) == (0, 3, 4)
        assert vocab.encode("E T'O") == [5, 4, 6, 9, 8]


class TestFromScratch:
    def test_the_head_writes_one_symbol_per_vocabulary_entry(self):
        vocab = Vocabulary.from_text(["abc"])

        built = model.from_scratch(
            vocab,
            ModelConfig(
                hidden_size=32, num_hidden_layers=2, num_attention_heads=2, intermediate_size=64
            ),
        )

        assert built.config.vocab_size == len(vocab) == 6
        assert built.lm_head.out_features == 6
        assert built.config.pad_token_id == vocab.blank == 0
        assert built.config.ctc_loss_reduction == "mean"

    def test_the_base_architecture_is_the_default(self):
        vocab = Vocabulary.from_text(["abc"])

        built = model.from_scratch(vocab, ModelConfig())

        assert built.config.hidden_size == 768
        assert built.config.num_hidden_layers == 12
        assert built.config.intermediate_size == 3072

    def test_the_weights_depend_on_the_seed(self):
        vocab = Vocabulary.from_text(["abc"])
        sizes = ModelConfig(
            hidden_size=16, num_hidden_layers=1, num_attention_heads=2, intermediate_size=32
        )

        torch.manual_seed(1)
        first = model.from_scratch(vocab, sizes)
        torch.manual_seed(1)
        second = model.from_scratch(vocab, sizes)
        torch.manual_seed(2)
        third = model.from_scratch(vocab, sizes)

        assert torch.equal(first.lm_head.weight, second.lm_head.weight)
        assert not torch.equal(first.lm_head.weight, third.lm_head.weight)


class TestConfigureTraining:
    def test_masking_and_loss_follow_the_settings(self):
        vocab = Vocabulary.from_text(["abc"])
        built = model.from_scratch(vocab, ModelConfig())
        settings = TrainConfig(
            mask_time_prob=0.1,
            mask_feature_prob=0.2,
            freeze_feature_encoder=True,
            ctc_zero_infinity=True,
        )

        model.configure_training(built, settings)

        assert (built.config.mask_time_prob, built.config.mask_feature_prob) == (0.1, 0.2)
        assert built.config.ctc_loss_reduction == "mean"
        assert built.config.ctc_zero_infinity is True
        assert not built.wav2vec2.feature_extractor.conv_layers[0].conv.weight.requires_grad

    def test_the_feature_encoder_stays_trainable_when_asked(self):
        vocab = Vocabulary.from_text(["abc"])
        built = model.from_scratch(vocab, ModelConfig())

        model.configure_training(built, TrainConfig(freeze_feature_encoder=False))

        assert built.wav2vec2.feature_extractor.conv_layers[0].conv.weight.requires_grad


def test_frame_count_follows_the_feature_encoder():
    vocab = Vocabulary.from_text(["abc"])
    built = model.from_scratch(vocab, ModelConfig())

    assert model.frame_count(built, 16000) == 49
    assert model.frame_count(built, 32000) == 99


def test_build_reads_a_config(tmp_path):
    config = load_config(write_config(tmp_path, config_data(init={"mode": "scratch"})), register())
    vocab = Vocabulary.from_text(["abc"])

    built, found = model.build(config, vocab)

    assert found is vocab
    assert built.config.vocab_size == 6


def test_build_from_scratch_needs_a_vocabulary(tmp_path):
    config = load_config(write_config(tmp_path, config_data(init={"mode": "scratch"})), register())

    with pytest.raises(ValueError, match="vocabulary"):
        model.build(config)


def test_init_config_defaults_are_empty():
    assert InitConfig("scratch") == InitConfig("scratch", None, None, None)
