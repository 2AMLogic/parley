"""Manifests are read once and gated as the same documents their loaders go on to use."""

from pathlib import Path

import pytest
import yaml

from tests.sources.support import ACCEPTED, PENDING, REJECTED, write_register
from tests.training.support import CONFIG, merged, reads_of
from training.mt import backtranslate, evaluate
from training.mt.common import MtError
from training.mt.config import Config


def backtranslation_manifest(root: Path, **fields) -> Path:
    """A back-translation manifest: the accepted source, Spanish, one text file."""
    (root / "mono.txt").write_text("la casa es muy grande\n", encoding="utf-8")
    path = root / "mono.yml"
    described = {"source": ACCEPTED, "language": "es", "files": ["mono.txt"], **fields}
    path.write_text(yaml.safe_dump(described, sort_keys=False), encoding="utf-8")
    return path


def evaluation_manifest(root: Path, **fields) -> Path:
    """An evaluation manifest: the accepted source and a file for each language."""
    (root / "test.en").write_text("the house is very big\n", encoding="utf-8")
    (root / "test.es").write_text("la casa es muy grande\n", encoding="utf-8")
    path = root / "test.yml"
    described = {"name": "test", "source": ACCEPTED, "files": {"en": "test.en", "es": "test.es"}}
    path.write_text(yaml.safe_dump({**described, **fields}, sort_keys=False), encoding="utf-8")
    return path


def read_test_set(path: Path) -> None:
    """Read ``path`` as the evaluate stage does when the config names it as the test set."""
    setting = {"test_set": {"manifest": str(path)}}
    evaluate.test_set(Config.from_dict(merged(CONFIG, eval=setting)), path.parent)


@pytest.mark.parametrize(
    ("reader", "manifest"),
    [
        pytest.param(backtranslate.read_manifest, backtranslation_manifest, id="back-translation"),
        pytest.param(read_test_set, evaluation_manifest, id="evaluation"),
    ],
)
class TestManifestReaders:
    def test_a_manifest_is_read_once(self, tmp_path, monkeypatch, reader, manifest):
        write_register(tmp_path)
        path = manifest(tmp_path)

        with reads_of(monkeypatch, path) as reads:
            reader(path)

        assert len(reads) == 1

    def test_a_source_nested_anywhere_in_the_manifest_is_refused(self, tmp_path, reader, manifest):
        write_register(tmp_path)
        inputs = [{"name": "first"}, {"name": "second", "source": REJECTED}]
        path = manifest(tmp_path, inputs=inputs)

        with pytest.raises(MtError) as refused:
            reader(path)

        assert str(refused.value) == (
            f"{path} is refused by the licence gate:\n"
            f"{path}: $.inputs[1].source: '{REJECTED}' is rejected in sources.yml: "
            "Non-commercial licence."
        )

    @pytest.mark.parametrize(
        ("source", "wording"),
        [(REJECTED, "is rejected in sources.yml"), (PENDING, "is pending in sources.yml")],
    )
    def test_a_source_the_register_does_not_accept_is_refused(
        self, tmp_path, reader, manifest, source, wording
    ):
        write_register(tmp_path)

        with pytest.raises(MtError, match=wording):
            reader(manifest(tmp_path, source=source))

    @pytest.mark.parametrize(
        ("content", "wording"),
        [
            (b"source: [librispeech\n", "not valid YAML"),
            (f"source: {ACCEPTED}\nsource: {REJECTED}\n".encode(), "duplicate key 'source'"),
            (b"\xff\xfe\x00source", "cannot be read"),
        ],
    )
    def test_a_manifest_that_cannot_be_read_is_refused_after_one_read(
        self, tmp_path, monkeypatch, reader, manifest, content, wording
    ):
        write_register(tmp_path)
        path = manifest(tmp_path)
        path.write_bytes(content)

        with reads_of(monkeypatch, path) as reads, pytest.raises(MtError, match=wording):
            reader(path)

        assert len(reads) == 1

    def test_a_manifest_holding_two_documents_is_refused(self, tmp_path, reader, manifest):
        write_register(tmp_path)
        path = manifest(tmp_path)
        path.write_text(path.read_text(encoding="utf-8") + "---\nname: another\n", encoding="utf-8")

        with pytest.raises(MtError, match="exactly one YAML document"):
            reader(path)
