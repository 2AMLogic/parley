"""The model of a config: a CTC head on wav2vec 2.0, from an accepted checkpoint or from scratch."""

from __future__ import annotations

from collections.abc import Iterable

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


def _training_vocabulary(vocab: Vocabulary | Iterable[str] | None) -> Vocabulary:
    if isinstance(vocab, Vocabulary):
        return vocab
    if vocab is None:
        raise ValueError("a new CTC head needs a vocabulary built from its training text")
    return Vocabulary.from_text(vocab)


def from_checkpoint(
    init: InitConfig, vocab: Vocabulary | Iterable[str] | None = None
) -> tuple[Wav2Vec2ForCTC, Vocabulary]:
    """Keep a trained CTC head and its ids, or fit a new head to the training alphabet."""
    from transformers import Wav2Vec2CTCTokenizer

    config = Wav2Vec2Config.from_pretrained(init.checkpoint, revision=init.revision)
    if {"Wav2Vec2ForPreTraining", "Wav2Vec2Model"}.intersection(config.architectures or ()):
        vocab = _training_vocabulary(vocab)
        config.vocab_size = len(vocab)
        config.pad_token_id = vocab.blank
        config.bos_token_id = config.eos_token_id = None
    else:
        tokenizer = Wav2Vec2CTCTokenizer.from_pretrained(init.checkpoint, revision=init.revision)
        vocab = vocabulary_of(tokenizer)
        if len(vocab) != config.vocab_size:
            raise ValueError(
                f"{init.checkpoint}: its tokenizer holds {len(vocab)} symbols but its head writes "
                f"{config.vocab_size}"
            )
    model = Wav2Vec2ForCTC.from_pretrained(init.checkpoint, revision=init.revision, config=config)
    return model, vocab


def build(
    config: Config, vocab: Vocabulary | Iterable[str] | None = None
) -> tuple[Wav2Vec2ForCTC, Vocabulary]:
    """Build the model, consuming normalised training text only when it needs a vocabulary."""
    if config.init.mode == "scratch":
        vocab = _training_vocabulary(vocab)
        return from_scratch(vocab, config.model), vocab
    return from_checkpoint(config.init, vocab)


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
