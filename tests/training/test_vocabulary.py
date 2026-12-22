"""The shared byte-level vocabulary."""

from pathlib import Path

import pytest

from tests.training.support import pair
from training.mt import vocabulary
from training.mt.common import BOS, EOS, MtError, sha256_file


def pairs_file(tmp_path: Path, count: int = 200) -> Path:
    path = tmp_path / "train.tsv"
    path.write_text(
        "".join(f"{src}\t{tgt}\n" for src, tgt in (pair(number) for number in range(count))),
        encoding="utf-8",
    )
    return path


def trained(tmp_path: Path, count: int = 200, size: int = 300) -> Path:
    path = tmp_path / f"tokenizer-{count}-{size}.json"
    vocabulary.train(pairs_file(tmp_path, count), size, 1000, path)
    return path


def test_training_is_reproducible(tmp_path: Path):
    pairs = pairs_file(tmp_path)
    first = vocabulary.train(pairs, 300, 1000, tmp_path / "one.json")
    second = vocabulary.train(pairs, 300, 1000, tmp_path / "two.json")
    assert first == second == {"size": 300, "sha256": sha256_file(tmp_path / "one.json")}
    assert sha256_file(tmp_path / "two.json") == first["sha256"]


def test_the_four_special_tokens_come_first():
    tokenizer = vocabulary.build(260)
    assert [tokenizer.token_to_id(name) for name in ("<pad>", "<unk>", "<s>", "</s>")] == [
        0,
        1,
        2,
        3,
    ]


def test_encode_wraps_and_truncates_then_decodes_exactly(tmp_path: Path):
    tokenizer = vocabulary.load(trained(tmp_path))
    ids = vocabulary.encode(tokenizer, ["Hola, café! ¿Qué?"], 24)[0]
    assert ids[0] == BOS and ids[-1] == EOS
    assert vocabulary.decode(tokenizer, [ids]) == ["Hola, café! ¿Qué?"]
    long = " ".join(["palabra"] * 50)
    assert len(vocabulary.encode(tokenizer, [long], 24)[0]) == 24
    tokens = vocabulary.load(trained(tmp_path)).encode(long).tokens
    assert "<unk>" not in tokens and len(tokens) > 24


def test_a_size_the_text_cannot_support_is_reported(tmp_path: Path):
    with pytest.raises(MtError, match="2000"):
        vocabulary.train(pairs_file(tmp_path, 5), 2000, 1000, tmp_path / "tokenizer.json")
