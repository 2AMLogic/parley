"""The model of a config: a CTC head on wav2vec 2.0, from an accepted checkpoint or from scratch."""

from __future__ import annotations

import torch
from transformers import Wav2Vec2Config, Wav2Vec2ForCTC

from training.asr.config import Config, InitConfig, ModelConfig, TrainConfig
from training.asr.vocabulary import Vocabulary


def vocabulary_of(tokenizer) -> Vocabulary:
    """The vocabulary a checkpoint's tokenizer carries, in the checkpoint's id order."""
    size = len(tokenizer)
    return Vocabulary([tokenizer.convert_ids_to_tokens(index) for index in range(size)])


def from_scratch(vocab: Vocabulary, model: ModelConfig) -> Wav2Vec2ForCTC:
    """A wav2vec 2.0 model with random weights, sized by ``model``, writing ``vocab``."""
    config = Wav2Vec2Config(
        vocab_size=len(vocab),
        pad_token_id=vocab.blank,
        hidden_size=model.hidden_size,
        num_hidden_layers=model.num_hidden_layers,
        num_attention_heads=model.num_attention_heads,
        intermediate_size=model.intermediate_size,
        ctc_loss_reduction="mean",
    )
    return Wav2Vec2ForCTC(config)


def from_checkpoint(init: InitConfig) -> tuple[Wav2Vec2ForCTC, Vocabulary]:
    """The model and vocabulary of the checkpoint ``init`` names, at its pinned revision."""
    from transformers import Wav2Vec2CTCTokenizer

    tokenizer = Wav2Vec2CTCTokenizer.from_pretrained(init.checkpoint, revision=init.revision)
    model = Wav2Vec2ForCTC.from_pretrained(init.checkpoint, revision=init.revision)
    vocab = vocabulary_of(tokenizer)
    if len(vocab) != model.config.vocab_size:
        raise ValueError(
            f"{init.checkpoint}: its tokenizer holds {len(vocab)} symbols but its head writes "
            f"{model.config.vocab_size}"
        )
    return model, vocab


def build(config: Config, vocab: Vocabulary | None = None) -> tuple[Wav2Vec2ForCTC, Vocabulary]:
    """The model a config starts from, and its vocabulary."""
    if config.init.mode == "scratch":
        if vocab is None:
            raise ValueError("a model from scratch needs a vocabulary built from its training text")
        model = from_scratch(vocab, config.model)
    else:
        model, vocab = from_checkpoint(config.init)
    return model, vocab


def configure_training(model: Wav2Vec2ForCTC, train: TrainConfig) -> None:
    """Set how the model behaves while it trains: masking, loss reduction and the frozen encoder."""
    model.config.mask_time_prob = train.mask_time_prob
    model.config.mask_feature_prob = train.mask_feature_prob
    model.config.ctc_loss_reduction = "mean"
    model.config.ctc_zero_infinity = train.ctc_zero_infinity
    if train.freeze_feature_encoder:
        model.freeze_feature_encoder()


def frame_count(model: Wav2Vec2ForCTC, samples: int) -> int:
    """How many frames the feature encoder makes from ``samples`` audio samples."""
    finder = getattr(model, "_get_feat_extract_output_lengths", None)
    if finder is None:
        return samples // 320
    return int(finder(torch.tensor(samples)))
