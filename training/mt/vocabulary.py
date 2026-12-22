"""One byte-level BPE vocabulary shared by both languages.

Byte-level means no sentence has an unknown token: names, numbers and code-switching are always
spelled in bytes the model has seen, and every translation decodes back to the exact text.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from tokenizers import (
    Tokenizer,
    decoders,
    models,
    normalizers,
    pre_tokenizers,
    processors,
    trainers,
)

from training.mt.common import (
    BOS,
    BUCKET_SCALE,
    EOS,
    SPECIALS,
    UNK,
    MtError,
    sha256_file,
    stable_hash,
)

VOCABULARY_FILE = "tokenizer.json"


def build(size: int) -> Tokenizer:
    tokenizer = Tokenizer(models.BPE(unk_token=SPECIALS[UNK]))
    tokenizer.add_special_tokens(list(SPECIALS))
    tokenizer.normalizer = normalizers.NFC()
    tokenizer.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False, use_regex=True)
    tokenizer.decoder = decoders.ByteLevel()
    tokenizer.post_processor = processors.TemplateProcessing(
        single=f"{SPECIALS[BOS]} $A {SPECIALS[EOS]}",
        special_tokens=[(SPECIALS[BOS], BOS), (SPECIALS[EOS], EOS)],
    )
    return tokenizer


def _texts(pairs: Path, sample_pairs: int) -> Iterator[str]:
    """Both sides of about ``sample_pairs`` pairs, chosen by a stable hash of each line."""
    total = sum(1 for _ in pairs.open(encoding="utf-8"))
    rate = BUCKET_SCALE if total <= sample_pairs else sample_pairs * BUCKET_SCALE // total
    with pairs.open(encoding="utf-8") as handle:
        for line in handle:
            if rate == BUCKET_SCALE or stable_hash(line) < rate:
                yield from line.rstrip("\n").split("\t")


def train(pairs: Path, size: int, sample_pairs: int, path: Path) -> dict:
    """Learn the vocabulary from ``pairs`` (a TSV of source and target), save it to ``path``."""
    tokenizer = build(size)
    trainer = trainers.BpeTrainer(
        vocab_size=size,
        special_tokens=list(SPECIALS),
        initial_alphabet=pre_tokenizers.ByteLevel.alphabet(),
        show_progress=False,
    )
    tokenizer.train_from_iterator(_texts(pairs, sample_pairs), trainer)
    learned = tokenizer.get_vocab_size()
    if learned != size:
        raise MtError(
            f"the vocabulary has {learned} tokens, not the {size} asked for: use more pairs"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    tokenizer.save(str(path))
    return {"size": learned, "sha256": sha256_file(path)}


def load(path: Path) -> Tokenizer:
    return Tokenizer.from_file(str(path))


def encode(tokenizer: Tokenizer, texts: list[str], max_tokens: int) -> list[list[int]]:
    """Token ids for each text, wrapped in ``<s>`` and ``</s>`` and at most ``max_tokens`` long."""
    tokenizer.enable_truncation(max_length=max_tokens)
    return [encoding.ids for encoding in tokenizer.encode_batch(texts)]


def decode(tokenizer: Tokenizer, sequences: list[list[int]]) -> list[str]:
    return tokenizer.decode_batch(sequences, skip_special_tokens=True)
