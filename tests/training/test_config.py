"""Training configurations are validated strictly and gated against the source register."""

from pathlib import Path

import pytest

from sources.check import check
from tests.training.support import CONFIG, REPO, install_register, merged, write_config
from training.mt.common import MtError
from training.mt.config import load

CONFIGS = REPO / "training" / "mt" / "configs"


def test_load_gates_the_config_and_fills_defaults(tmp_path: Path):
    install_register(tmp_path)
    config = load(write_config(tmp_path))
    assert config.name == "tiny-en-es"
    assert (config.src, config.tgt) == ("en", "es")
    assert config.sources == ["europarl"]
    assert config.train["label_smoothing"] == 0.1
    assert config.evaluation["test_set"] == "heldout"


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
    ],
)
def test_bad_configs_are_refused_with_the_reason(tmp_path: Path, overrides, message):
    install_register(tmp_path)
    path = write_config(tmp_path, merged(CONFIG, **overrides))
    with pytest.raises(MtError, match=message):
        load(path)


def test_a_config_without_a_register_is_refused(tmp_path: Path):
    with pytest.raises(MtError, match="sources.yml"):
        load(write_config(tmp_path))


def test_the_gate_passes_for_every_config_in_the_repository():
    result = check(REPO)
    assert result.problems == []
    assert set(REPO.glob("training/*/configs/*.yml")) <= set(result.files)
    checked = [path.name for path in result.files if path.parent == CONFIGS]
    assert checked == ["baseline-en-es.yml", "baseline-es-en.yml", "smoke-en-es.yml"]


def test_committed_configs_load_and_name_the_accepted_sources():
    for path in sorted(CONFIGS.glob("*.yml")):
        config = load(path, root=REPO)
        assert "europarl" in config.sources, path
        assert "paracrawl" not in config.sources, path
