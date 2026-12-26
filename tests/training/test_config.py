"""Training configurations are validated strictly and gated against the source register."""

from pathlib import Path

import pytest

from sources.check import check, check_file
from sources.register import load_register
from tests.sources.support import ACCEPTED, PENDING, REJECTED, write_register
from tests.training.support import CONFIG, REPO, install_register, merged, reads_of, write_config
from training.mt.common import MtError
from training.mt.config import Config, load

CONFIGS = REPO / "training" / "mt" / "configs"
SMOKE = CONFIGS / "smoke-en-es.yml"


def test_load_gates_the_config_and_fills_defaults(tmp_path: Path):
    install_register(tmp_path)
    config = load(write_config(tmp_path))
    assert config.name == "tiny-en-es"
    assert (config.src, config.tgt) == ("en", "es")
    assert config.sources == ["europarl"]
    assert config.train["label_smoothing"] == 0.1
    assert config.evaluation["test_set"] == "heldout"
    assert config.model["ternary"] is False and config.model["ternary_group_size"] is None


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"sources": ["paracrawl"]}, "rejected"),
        ({"sources": ["not-a-source"]}, "not listed"),
        ({"sources": []}, "list of source ids"),
        ({"sources": "europarl"}, "list of source ids"),
        ({"direction": "en-fr"}, "direction"),
        ({"model": {"heads": 3}}, "divisible"),
        ({"eval": {"test_set": "newstest"}}, "test_set"),
        ({"vocab": {"size": 16}}, "at least 260"),
        ({"vocab": {"max_tokens": 600}}, "between 8 and"),
        ({"train": {"lr": 0.0}}, "lr"),
        ({"data": {"dev_fraction": 0.4, "test_fraction": 0.4}}, "at most 0.5"),
        ({"model": {"d_modle": 64}}, "unknown setting"),
        ({"nmae": "typo"}, "unknown top-level key"),
        ({"seed": -1}, "seed"),
        ({"name": "Bad Name"}, "name"),
        ({"train": "fast"}, "mapping"),
        ({"model": {"ternary": "yes"}}, "model.ternary must be true or false"),
        ({"model": {"ternary_group_size": 8}}, "needs model.ternary: true"),
        ({"model": {"ternary": True, "ternary_group_size": 0}}, "at least 1"),
        ({"model": {"ternary": True, "ternary_group_size": 24}}, "must divide model.d_model"),
        (
            {"model": {"ternary": True, "ternary_group_size": 32, "d_ff": 48}},
            "must divide model.d_ff",
        ),
        ({"dataset": None}, "'dataset' is missing"),
        ({"dataset": "no Parley data"}, "'dataset' must be `none`"),
        ({"dataset": {"name": "parley"}}, "'dataset' must be `none`"),
        ({"dataset": {"name": "Parley", "version": "0.1.0"}}, "'dataset' must be `none`"),
        ({"dataset": {"name": "parley", "version": "0.1"}}, "'dataset' must be `none`"),
        (
            {"dataset": {"name": "parley", "version": "0.1.0", "split": "train"}},
            "'dataset' must be `none`",
        ),
    ],
)
def test_bad_configs_are_refused_with_the_reason(tmp_path: Path, overrides, message):
    install_register(tmp_path)
    path = write_config(tmp_path, merged(CONFIG, **overrides))
    with pytest.raises(MtError, match=message):
        load(path)


def test_a_config_says_whether_its_pairs_came_from_a_parley_release(tmp_path: Path):
    install_register(tmp_path)
    assert load(write_config(tmp_path)).dataset is None
    release = {"name": "parley", "version": "0.1.0"}

    config = load(write_config(tmp_path, merged(CONFIG, dataset=release)))

    assert config.dataset == release
    assert config.raw["dataset"] == release


def test_a_record_made_before_the_dataset_key_reads_as_no_parley_release():
    record = merged(CONFIG, dataset=None)

    config = Config.from_record(record)

    assert config.dataset is None and config.raw["dataset"] == "none"
    assert "dataset" not in record
    with pytest.raises(MtError, match="'dataset' is missing"):
        Config.from_dict(record)


def test_a_record_that_has_a_dataset_is_held_to_it():
    release = {"name": "parley", "version": "0.1.0"}

    assert Config.from_record(merged(CONFIG, dataset=release)).dataset == release
    with pytest.raises(MtError, match="'dataset' must be `none`"):
        Config.from_record(merged(CONFIG, dataset="no Parley data"))
    with pytest.raises(MtError, match="must be a mapping"):
        Config.from_record(None)


def test_every_committed_config_says_whether_its_pairs_came_from_a_parley_release():
    for path in sorted(CONFIGS.glob("*.yml")):
        config = load(path, root=REPO)
        assert config.dataset is None, path


def test_a_config_without_a_register_is_refused(tmp_path: Path):
    with pytest.raises(MtError, match="sources.yml"):
        load(write_config(tmp_path))


def test_the_gate_passes_for_every_config_in_the_repository():
    result = check(REPO)
    assert result.problems == []
    assert set(REPO.glob("training/*/configs/*.yml")) <= set(result.files)
    checked = [path.name for path in result.files if path.parent == CONFIGS]
    assert checked == [
        "baseline-en-es.yml",
        "baseline-es-en.yml",
        "smoke-en-es.yml",
        "ternary-en-es.yml",
        "ternary-es-en.yml",
    ]


def test_committed_configs_load_and_name_the_accepted_sources():
    for path in sorted(CONFIGS.glob("*.yml")):
        config = load(path, root=REPO)
        assert "europarl" in config.sources, path
        assert "paracrawl" not in config.sources, path


def test_load_reads_the_config_once(monkeypatch):
    with reads_of(monkeypatch, SMOKE) as reads:
        load(SMOKE, root=REPO)

    assert len(reads) == 1


@pytest.mark.parametrize(
    ("source", "line"),
    [
        (REJECTED, f"'{REJECTED}' is rejected in sources.yml: Non-commercial licence."),
        (
            PENDING,
            f"'{PENDING}' is pending in sources.yml, not accepted: it needs an operator ruling",
        ),
        ("not-a-source", "'not-a-source' is not listed in sources.yml"),
    ],
)
def test_the_refusal_names_each_refused_source_once_with_its_place_and_status(
    tmp_path: Path, source, line
):
    write_register(tmp_path)
    path = write_config(tmp_path, merged(CONFIG, sources=[ACCEPTED, source]))

    with pytest.raises(MtError) as refused:
        load(path)

    assert (
        str(refused.value)
        == f"{path} is refused by the licence gate:\n{path}: $.sources[1]: {line}"
    )


PADDED = "'sources' must list source ids without surrounding spaces, not ' europarl '"


def test_a_padded_source_id_is_refused_though_the_file_gate_trims_it(tmp_path: Path):
    install_register(tmp_path)
    path = write_config(tmp_path, merged(CONFIG, sources=[" europarl "]))
    assert check_file(path, load_register(tmp_path / "sources.yml")) == []

    with pytest.raises(MtError) as refused:
        load(path)

    assert str(refused.value) == f"{path}: {PADDED}"


def test_a_config_held_in_memory_refuses_a_padded_source_id_as_the_file_does():
    with pytest.raises(MtError) as refused:
        Config.from_dict(merged(CONFIG, sources=[" europarl "]))

    assert str(refused.value) == f"the configuration: {PADDED}"


@pytest.mark.parametrize(
    ("text", "wording"),
    [
        ("sources: [europarl\n", "not valid YAML"),
        ("sources: [europarl]\nsources: [paracrawl]\n", "duplicate key 'sources'"),
    ],
)
def test_a_config_that_cannot_be_parsed_is_refused_after_one_read(
    tmp_path: Path, monkeypatch, text, wording
):
    install_register(tmp_path)
    path = tmp_path / "config.yml"
    path.write_text(text, encoding="utf-8")

    with reads_of(monkeypatch, path) as reads, pytest.raises(MtError, match=wording):
        load(path)

    assert len(reads) == 1


def test_a_config_holding_two_documents_is_refused(tmp_path: Path):
    install_register(tmp_path)
    path = write_config(tmp_path)
    path.write_text(path.read_text(encoding="utf-8") + "---\nname: another\n", encoding="utf-8")

    with pytest.raises(MtError, match="exactly one YAML document"):
        load(path)
