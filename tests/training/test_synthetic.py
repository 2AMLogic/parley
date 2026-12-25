"""Training on back-translated pairs: what is refused, where they go and what is recorded."""

from pathlib import Path

import pytest
import torch
import yaml

from tests.training.support import CONFIG, corpus, install_register, merged, pair, write_config
from training.mt import backtranslate, card, data, train, vocabulary
from training.mt.common import MtError, read_json, sha256_file, write_json
from training.mt.config import Config, load
from training.mt.corpora import CORPORA
from training.mt.translate import Translator

MONO = "librispeech"  # accepted in sources.yml, with no fetch recipe
DIGEST = "c" * 64
MAX_TOKENS = 96  # the synthetic corpus spells most words byte by byte


def synthetic_dir(
    root: Path,
    lines: list[str] | None = None,
    *,
    source: str = MONO,
    direction: str = "en-es",
    trained_on: tuple[str, ...] = ("europarl",),
) -> Path:
    """A back-translation output directory, as ``backtranslate`` lays one out."""
    out = root / "synthetic"
    out.mkdir(exist_ok=True)
    if lines is None:
        lines = ["\t".join(pair(number)) for number in range(1000, 1012)]
    (out / "pairs.tsv").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    write_json(
        out / "provenance.json",
        {
            "source": source,
            "model": {
                "run": "tiny-es-en",
                "checkpoint_sha256": DIGEST,
                "trained_on": list(trained_on),
            },
            "decoding": "greedy",
            "max_tokens": MAX_TOKENS,
            "sha256": {"pairs.tsv": sha256_file(out / "pairs.tsv")},
        },
    )
    (out / "manifest.yml").write_text(
        yaml.safe_dump({"direction": direction, "sources": [source]}), encoding="utf-8"
    )
    return out


def configure(root: Path, synthetic: Path | None, name: str = "tiny-en-es", **data_keys) -> Config:
    settings = {"synthetic": str(synthetic) if synthetic else None, "max_chars": 200, **data_keys}
    config = merged(CONFIG, name=name, data=settings, vocab={"max_tokens": MAX_TOKENS})
    return load(write_config(root, config, f"{name}.yml"))


def build(config: Config, root: Path) -> Path:
    """prepare, vocab and encode in the run directory."""
    work = root / config.name
    data.prepare(config, work, corpus(root))
    vocabulary.train(
        work / "data" / "train.tsv",
        config.vocab["size"],
        config.vocab["sample_pairs"],
        work / vocabulary.VOCABULARY_FILE,
    )
    train.encode(config, work)
    return work


def test_synthetic_pairs_join_the_training_split_and_no_other(tmp_path: Path):
    install_register(tmp_path)
    assert MONO not in CORPORA
    plain = build(configure(tmp_path, None, "plain-en-es"), tmp_path)
    mixed = build(configure(tmp_path, synthetic_dir(tmp_path)), tmp_path)

    for name in ("test.tsv", "dev.tsv", "train.tsv"):
        assert (mixed / "data" / name).read_bytes() == (plain / "data" / name).read_bytes()
    for split in ("dev", "test"):
        first, second = (train.load_encoded(w / "data" / f"{split}.pt") for w in (plain, mixed))
        for side in train.SIDES:
            assert torch.equal(first[side]["ids"], second[side]["ids"])
            assert torch.equal(first[side]["offsets"], second[side]["offsets"])

    before, after = (train.load_encoded(w / "data" / "train.pt") for w in (plain, mixed))
    used = after["synthetic"]["pairs"]
    assert used > 0 and after["pairs"] == before["pairs"] + used
    for side in train.SIDES:
        offsets = after[side]["offsets"]
        assert len(offsets) == after["pairs"] + 1 and int(offsets[-1]) == len(after[side]["ids"])
        assert torch.equal(after[side]["ids"][: len(before[side]["ids"])], before[side]["ids"])
    tokenizer = vocabulary.load(mixed / vocabulary.VOCABULARY_FILE)
    last = train.pad_batch(after, "tgt", [after["pairs"] - 1])
    cleaned = (mixed / "data" / "synthetic.tsv").read_text(encoding="utf-8").splitlines()
    assert vocabulary.decode(tokenizer, last.tolist())[0].strip() == cleaned[-1].split("\t")[1]


def test_the_run_and_card_state_the_pairs_used_their_source_and_generator(tmp_path: Path):
    install_register(tmp_path)
    good = ["\t".join(pair(number)) for number in (1000, 1001, 1002)]
    lines = [
        *good,
        good[0],  # duplicate
        "\tla casa",  # empty side
        "one\ttwo\tthree",  # not a pair
        "a\t" + "b" * 100,  # length ratio
        "the house " * 19 + "\t" + "la casa " * 19,  # over vocab.max_tokens
    ]
    out = synthetic_dir(tmp_path, lines, trained_on=("un-parallel-corpus",))
    config = configure(tmp_path, out)
    work = build(config, tmp_path)
    run = train.run(config, work, "cpu")

    record = run["synthetic"]
    assert (record["read"], record["pairs"], record["dropped_truncated"]) == (8, 3, 1)
    assert record["dropped"]["duplicate"] == 1 and record["dropped"]["misaligned"] == 2
    assert record["dropped"]["ratio"] == 1
    assert record["source"] == MONO and record["checkpoint_sha256"] == DIGEST
    assert read_json(work / "run.json")["synthetic"] == record
    assert run["sources"] == ["europarl", MONO]
    assert torch.load(work / "best.pt", weights_only=True)["sources"] == ["europarl", MONO]

    text = card.model_card(work)
    training_data, attribution = text.split("(CLAUDE.md rule 3).\n")
    assert "**Synthetic training pairs:** 3 back-translated pairs" in training_data
    assert "- **LibriSpeech**, version" in training_data
    assert f"`{DIGEST}`" in training_data
    assert card.UN_ACKNOWLEDGEMENT in training_data
    assert "- LibriSpeech: " in attribution and "- UN Parallel Corpus: " in attribution


def tampered(root: Path) -> Path:
    out = synthetic_dir(root)
    with (out / "pairs.tsv").open("a", encoding="utf-8") as handle:
        handle.write("the house\tla casa\n")
    return out


def unlimited(root: Path) -> Path:
    out = synthetic_dir(root)
    provenance = read_json(out / "provenance.json")
    del provenance["max_tokens"]
    write_json(out / "provenance.json", provenance)
    return out


REFUSALS = [
    pytest.param(
        lambda root: synthetic_dir(root, source="paracrawl"),
        "their source 'paracrawl' is rejected",
        id="source",
    ),
    pytest.param(
        lambda root: synthetic_dir(root, direction="es-en"), "direction is 'es-en'", id="direction"
    ),
    pytest.param(tampered, "does not match the digest", id="digest"),
    pytest.param(
        lambda root: synthetic_dir(root, trained_on=("europarl", "paracrawl")),
        "generating model's source 'paracrawl' is rejected",
        id="chain",
    ),
    pytest.param(unlimited, "no token limit", id="token-limit"),
]


@pytest.mark.parametrize(("spoil", "reason"), REFUSALS)
def test_every_stage_refuses_unusable_pairs(tmp_path: Path, spoil, reason: str):
    install_register(tmp_path)
    plain = build(configure(tmp_path, None), tmp_path)
    config = configure(tmp_path, spoil(tmp_path))
    with pytest.raises(MtError, match=reason):
        data.prepare(config, tmp_path / "fresh", corpus(tmp_path))
    assert not (tmp_path / "fresh").exists()
    for stage in (train.encode, lambda c, w: train.run(c, w, "cpu")):
        with pytest.raises(MtError, match=reason):
            stage(config, plain)
    assert not (plain / "run.json").exists()


def test_training_refuses_data_that_does_not_match_the_configs_pairs(tmp_path: Path):
    install_register(tmp_path)
    config = configure(tmp_path, None)
    work = build(config, tmp_path)
    with_pairs = configure(tmp_path, synthetic_dir(tmp_path), "other-en-es")
    with pytest.raises(MtError, match="was not encoded with"):
        train.run(with_pairs, work, "cpu")
    train.encode(with_pairs, work)
    with pytest.raises(MtError, match="names none under data.synthetic"):
        train.run(config, work, "cpu")
    synthetic_dir(tmp_path, ["the house\tla casa"])
    with pytest.raises(MtError, match="was not encoded with"):
        train.run(with_pairs, work, "cpu")


def test_back_translation_output_trains_a_run_and_keeps_the_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    install_register(tmp_path)
    settings = {"name": "tiny-es-en", "direction": "es-en", "vocab": {"max_tokens": MAX_TOKENS}}
    reverse = load(write_config(tmp_path, merged(CONFIG, **settings), "r.yml"))
    generator = build(reverse, tmp_path)
    train.run(reverse, generator, "cpu")

    english = [pair(number)[0] for number in range(1000, 1004)]
    too_long = "the house is very big " * 8
    (tmp_path / "mono.txt").write_text("".join(f"{s}\n" for s in [*english, too_long]))
    manifest = tmp_path / "mono.yml"
    manifest.write_text(
        yaml.safe_dump({"source": MONO, "language": "es", "files": ["mono.txt"]}), encoding="utf-8"
    )
    # A five-step model writes nonsense, so stand in for its text, tab and newline included.
    monkeypatch.setattr(
        Translator, "__call__", lambda self, lines, batch=32: ["la casa\tes\ngrande"] * len(lines)
    )
    out = tmp_path / "synthetic"
    provenance = backtranslate.backtranslate(
        generator / "best.pt", manifest, out, device_name="cpu"
    )

    assert provenance["decoding"] == "greedy" and provenance["max_tokens"] == MAX_TOKENS
    assert provenance["pairs"] == 4 and provenance["dropped_truncated"] == 1
    written = (out / "pairs.tsv").read_text(encoding="utf-8").splitlines()
    assert written == [f"la casa es grande\t{sentence}" for sentence in english]

    config = configure(tmp_path, out, max_ratio=10.0)
    run = train.run(config, build(config, tmp_path), "cpu")
    record = run["synthetic"]
    assert record["pairs"] > 0 and record["generator_dropped_truncated"] == 1
    assert record["checkpoint_sha256"] == sha256_file(generator / "best.pt")

    # Back-translating with the new model still names every source behind it.
    write_json(
        out / "provenance.json",
        {**provenance, "model": {**provenance["model"], "trained_on": ["un-parallel-corpus"]}},
    )
    second = configure(tmp_path, out, "second-en-es", max_ratio=10.0)
    second_work = build(second, tmp_path)
    train.run(second, second_work, "cpu")
    manifest.write_text(
        yaml.safe_dump({"source": MONO, "language": "en", "files": ["mono.txt"]}), encoding="utf-8"
    )
    chained = backtranslate.backtranslate(
        second_work / "best.pt", manifest, tmp_path / "again", device_name="cpu"
    )
    assert chained["model"]["trained_on"] == ["europarl", MONO, "un-parallel-corpus"]
