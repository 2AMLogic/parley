"""Cleaning, de-duplication, splitting and checksum-pinned downloads."""

from pathlib import Path

import pytest

from tests.training.support import CONFIG, corpus, install_register, merged, pair, write_config
from training.mt import data
from training.mt.common import MtError, sha256_file
from training.mt.config import Config, load


def test_normalize_composes_strips_and_collapses():
    assert data.normalize("  A\u200b\u00a0b\t c \x00 \n") == "A b c"
    assert data.normalize("cafe\u0301") == "café"
    assert data.normalize(" \u00ad ") == ""


def test_keep_names_why_a_pair_is_dropped():
    limits = data.Limits(3, 20, 2.0, 10, 0, 0)
    assert data.keep("hello", "hola", limits) is None
    assert data.keep("hi", "hola", limits) == "short"
    assert data.keep("x" * 21, "hola", limits) == "long"
    assert data.keep("hello", "x" * 11, limits) == "ratio"


def test_split_follows_a_stable_hash_of_the_document_key():
    limits = data.Limits(3, 20, 2.0, 10, 100_000, 100_000)
    keys = [f"doc-{number}" for number in range(4000)]
    splits = [data.split_of(key, limits) for key in keys]
    assert splits == [data.split_of(key, limits) for key in keys]
    counts = {split: splits.count(split) for split in ("train", "dev", "test")}
    assert 300 < counts["dev"] < 500
    assert 300 < counts["test"] < 500
    assert counts["train"] > 3000


def prepare(tmp_path: Path, work_name: str = "work", **overrides) -> tuple[Config, dict, Path]:
    install_register(tmp_path)
    recipes = corpus(tmp_path)
    config = load(write_config(tmp_path, merged(CONFIG, **overrides) if overrides else None))
    record = data.prepare(config, tmp_path / work_name, recipes)
    return config, record, tmp_path / work_name


def test_prepare_cleans_dedupes_and_splits(tmp_path: Path):
    _, record, work = prepare(tmp_path)
    assert record["sources"] == ["europarl"]
    assert sum(record["pairs"].values()) + sum(record["dropped"].values()) == 302
    for split in ("train", "dev", "test"):
        lines = (work / "data" / f"{split}.tsv").read_text(encoding="utf-8").splitlines()
        assert len(lines) == record["pairs"][split]
        assert all(len(line.split("\t")) == 2 for line in lines)
        assert record["sha256"][f"{split}.tsv"] == sha256_file(work / "data" / f"{split}.tsv")
    assert record["pairs"]["dev"] > 0 and record["pairs"]["test"] > 0


def test_prepare_is_reproducible(tmp_path: Path):
    _, first, work_one = prepare(tmp_path, "one")
    _, second, work_two = prepare(tmp_path, "two")
    assert first["sha256"] == second["sha256"]
    assert first["pairs"] == second["pairs"]
    assert sha256_file(work_one / "data" / "raw" / "europarl.en") == sha256_file(
        work_two / "data" / "raw" / "europarl.en"
    )


def test_training_pairs_are_sampled_to_the_limit(tmp_path: Path):
    _, record, _ = prepare(tmp_path, data={"max_train_pairs": 40})
    assert record["pairs"]["train"] == 40


def test_a_source_without_a_recipe_is_refused(tmp_path: Path):
    with pytest.raises(MtError, match="no fetch recipe"):
        prepare(tmp_path, sources=["un-parallel-corpus"])


def test_fetch_refuses_a_file_that_does_not_match_its_digest(tmp_path: Path):
    texts = corpus(tmp_path)["europarl"]
    path = tmp_path / "downloads" / texts.downloads[0].name
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(MtError, match="does not match"):
        data.fetch(texts, tmp_path / "downloads")
    assert not path.with_name(path.name + ".part").exists()


def test_fetch_keeps_a_file_that_matches_its_digest(tmp_path: Path):
    texts = corpus(tmp_path, parts=2)["europarl"]
    paths = [tmp_path / "downloads" / item.name for item in texts.downloads]
    before = [path.stat().st_mtime_ns for path in paths]
    assert data.fetch(texts, tmp_path / "downloads") == paths
    assert [path.stat().st_mtime_ns for path in paths] == before


def test_extract_joins_split_archive_parts(tmp_path: Path):
    texts = corpus(tmp_path, parts=3)["europarl"]
    files = {lang: tmp_path / f"out.{lang}" for lang in ("en", "es")}
    data.extract(
        [tmp_path / "downloads" / item.name for item in texts.downloads],
        {texts.members[lang]: path for lang, path in files.items()},
    )
    assert files["en"].read_text(encoding="utf-8").splitlines()[0] == pair(0)[0]
    assert files["es"].read_text(encoding="utf-8").splitlines()[1] == pair(1)[1]


def test_extract_reports_a_missing_member_and_leaves_nothing_behind(tmp_path: Path):
    texts = corpus(tmp_path, parts=2)["europarl"]
    target = tmp_path / "out.fr"
    with pytest.raises(MtError, match="not found"):
        data.extract(
            [tmp_path / "downloads" / item.name for item in texts.downloads],
            {"corpus.fr": target, "corpus.en": tmp_path / "out.en"},
        )
    assert not target.exists() and not (tmp_path / "out.en").exists()


def test_aligned_refuses_files_of_different_lengths(tmp_path: Path):
    (tmp_path / "a.en").write_text("1\n2\n")
    (tmp_path / "a.es").write_text("1\n")
    with pytest.raises(MtError, match="same length"):
        list(data.aligned(tmp_path / "a.en", tmp_path / "a.es", None))


def test_aligned_keys_each_pair_by_document_or_by_block(tmp_path: Path):
    (tmp_path / "a.en").write_text("1\n2\n")
    (tmp_path / "a.es").write_text("uno\ndos\n")
    (tmp_path / "a.ids").write_text("doc-a en:1:1 es:1:1\n doc-b en:2:1 es:2:1\n")
    assert [
        key for _, _, key in data.aligned(tmp_path / "a.en", tmp_path / "a.es", tmp_path / "a.ids")
    ] == [
        "doc-a",
        "doc-b",
    ]
    assert [key for _, _, key in data.aligned(tmp_path / "a.en", tmp_path / "a.es", None)] == [
        "0",
        "0",
    ]


def test_limits_round_the_split_fractions_to_whole_buckets(tmp_path: Path):
    _, record, _ = prepare(tmp_path, data={"dev_fraction": 0.1, "test_fraction": 0.05})
    assert record["limits"]["dev_per_million"] == 100_000
    assert record["limits"]["test_per_million"] == 50_000
