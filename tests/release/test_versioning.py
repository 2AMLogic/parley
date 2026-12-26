"""A model card names the exact Parley release its model was trained on; a release has one tag."""

import re
from pathlib import Path

import pytest
import yaml

from release import versioning
from release.__main__ import main

REPO = Path(__file__).resolve().parents[2]
SPEECH_CARDS = sorted((REPO / "training" / "asr" / "model_cards").glob("*.md"))
TRANSLATION_CARDS = sorted(
    path for path in (REPO / "models" / "mt").glob("*.md") if path.name != "README.md"
)
NAMED = {"name": "parley", "version": "0.1.0"}


def card(front_matter):
    """A model card whose front matter is ``front_matter``, around a body that says nothing."""
    return f"---\n{front_matter}\n---\n\n# Model card: example\n\nA body.\n"


def test_the_front_matter_of_a_model_trained_on_a_release_names_it_exactly():
    text = versioning.front_matter(NAMED, ["un-parallel-corpus", "europarl"])

    assert text == (
        "---\n"
        "license: cc-by-4.0\n"
        "parley-dataset:\n"
        "  name: parley\n"
        "  version: 0.1.0\n"
        "parley-sources:\n"
        "- un-parallel-corpus\n"
        "- europarl\n"
        "---\n"
    )
    assert versioning.card_problems(text + "\n# Model card: example\n") == []


def test_the_front_matter_of_a_model_trained_on_no_release_says_so_and_lists_its_sources():
    text = versioning.front_matter(None, ["librispeech", "voxpopuli"])

    assert text == (
        "---\n"
        "license: cc-by-4.0\n"
        "parley-dataset: none\n"
        "parley-sources:\n"
        "- librispeech\n"
        "- voxpopuli\n"
        "---\n"
    )
    assert versioning.card_problems(text) == []


def test_a_card_with_no_source_to_list_writes_an_empty_list():
    text = versioning.front_matter(NAMED, [])

    assert "parley-sources: []\n" in text
    assert versioning.card_problems(text) == []


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (
            "license: cc-by-4.0\n",
            "the card's front matter has no `parley-dataset` field: name the Parley release the "
            "model was trained on by its `name` and `version`, or write `none` and list the "
            "sources under `parley-sources`",
        ),
        (
            "parley-dataset: none\n",
            "`none` says that no Parley release was used, so `parley-sources` must list the "
            "sources the model was trained on",
        ),
        (
            "parley-dataset: none\nparley-sources: []\n",
            "`none` says that no Parley release was used, so `parley-sources` must list the "
            "sources the model was trained on",
        ),
        (
            "parley-dataset:\n  name: parley\n",
            "`parley-dataset` must hold a release's `name` and `version` together, or be "
            "`none`; it is {'name': 'parley'}",
        ),
        (
            "parley-dataset:\n  name: parley\n  version: 0.1.0\n  licence: CC-BY-4.0\n",
            "`parley-dataset` must hold a release's `name` and `version` together, or be "
            "`none`; it is {'name': 'parley', 'version': '0.1.0', 'licence': 'CC-BY-4.0'}",
        ),
        (
            "parley-dataset: maybe\nparley-sources:\n  - europarl\n",
            "`parley-dataset` must hold a release's `name` and `version` together, or be "
            "`none`; it is 'maybe'",
        ),
        (
            "parley-dataset:\n  name: Parley\n  version: 0.1.0\n",
            "`parley-dataset`: name 'Parley' is not a release name, which is lower-case letters "
            "and digits separated by single hyphens",
        ),
        (
            "parley-dataset:\n  name: 12\n  version: 0.1.0\n",
            "`parley-dataset`: name 12 is not a release name, which is lower-case letters and "
            "digits separated by single hyphens",
        ),
        (
            "parley-dataset:\n  name: parley\n  version: 0.1\n",
            "`parley-dataset`: version 0.1 is not a release version, which is three numbers such "
            "as 0.1.0",
        ),
        (
            "parley-dataset:\n  name: parley\n  version: v0.1.0\n",
            "`parley-dataset`: version 'v0.1.0' is not a release version, which is three numbers "
            "such as 0.1.0",
        ),
        (
            "parley-dataset: none\nparley-sources: europarl\n",
            "`parley-sources` must be a list of source ids, not 'europarl'",
        ),
        (
            "parley-dataset: none\nparley-sources:\n  - europarl\n  - 7\n",
            "`parley-sources` must be a list of source ids, not ['europarl', 7]",
        ),
        (
            "parley-dataset: none\nparley-sources:\n  - europarl\n  - ''\n",
            "`parley-sources` must be a list of source ids, not ['europarl', '']",
        ),
        (
            "parley-dataset:\n  name: parley\n  version: 0.1.0\nparley-sources: none\n",
            "`parley-sources` must be a list of source ids, not 'none'",
        ),
    ],
)
def test_a_card_that_names_no_exact_dataset_version_fails(text, problem):
    assert versioning.card_problems(card(text)) == [problem]


def test_every_problem_is_reported():
    text = card("parley-dataset:\n  name: Parley\n  version: 0.1\nparley-sources: none\n")

    problems = versioning.card_problems(text)

    assert [re.match(r"`[a-z-]+`", problem)[0] for problem in problems] == [
        "`parley-dataset`",
        "`parley-dataset`",
        "`parley-sources`",
    ]


@pytest.mark.parametrize("text", ["", "# Model card: example\n", " \n---\n"])
def test_a_card_with_no_front_matter_names_no_dataset_version(text):
    assert versioning.card_problems(text) == [
        "the card has no front matter, so it names no dataset version"
    ]


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("license: cc-by-4.0\n", "the card's front matter does not end with `---`"),
        ("- a\n  list\n", "the card's front matter is not a mapping"),
        ("a: [unclosed\n", "the card's front matter is not YAML"),
    ],
)
def test_a_card_whose_front_matter_cannot_be_read_fails(text, problem):
    whole = card(text) if text != "license: cc-by-4.0\n" else "---\n" + text
    problems = versioning.card_problems(whole)

    assert len(problems) == 1 and problems[0].startswith(problem)


@pytest.mark.parametrize(
    ("closing", "readable"), [("  ---", False), ("---", True), ("--- ", True), ("---\t", True)]
)
def test_handwritten_card_closing_delimiters_match_the_hub(closing, readable):
    hub = pytest.importorskip("huggingface_hub")
    text = f"---\nparley-dataset: none\nparley-sources: [europarl]\n{closing}\n\n# A model\n"

    assert ("parley-dataset" in hub.ModelCard(text).data.to_dict()) == readable
    assert (not versioning.card_problems(text)) == readable


def test_a_front_matter_later_in_the_card_is_not_read():
    text = "# Model card: example\n\n---\nparley-dataset: none\nparley-sources: [europarl]\n---\n"

    assert versioning.card_problems(text) == [
        "the card has no front matter, so it names no dataset version"
    ]


def test_the_release_patterns_are_the_dataset_schemas_own():
    definitions = yaml.safe_load(
        (REPO / "schema" / "common.schema.json").read_text(encoding="utf-8")
    )["$defs"]

    assert versioning.SLUG.pattern == definitions["slug"]["pattern"]
    assert versioning.VERSION.pattern == definitions["version"]["pattern"]


def test_every_committed_model_card_names_its_dataset_version():
    assert len(SPEECH_CARDS) >= 2
    assert len(TRANSLATION_CARDS) >= 2

    for path in [*SPEECH_CARDS, *TRANSLATION_CARDS]:
        assert versioning.card_problems(path.read_text(encoding="utf-8")) == [], path


class TestTag:
    def test_a_dataset_release_is_tagged_by_its_version(self):
        assert versioning.tag_for("dataset", "0.1.0") == "dataset-v0.1.0"
        assert versioning.tag_for("dataset", "1.2.3-rc.1") == "dataset-v1.2.3-rc.1"

    def test_a_model_release_is_tagged_by_its_name_and_version(self):
        assert versioning.tag_for("model", "0.1.0", "parley-mt-en-es") == (
            "model-parley-mt-en-es-v0.1.0"
        )

    @pytest.mark.parametrize("kind", ["data", "DATASET", "", None])
    def test_no_other_kind_has_a_tag(self, kind):
        with pytest.raises(ValueError, match="dataset or model"):
            versioning.tag_for(kind, "0.1.0")

    def test_a_model_tag_needs_a_name(self):
        with pytest.raises(ValueError, match="name"):
            versioning.tag_for("model", "0.1.0")


class TestCheckCard:
    def test_a_card_that_cannot_be_read_is_a_problem_like_any_other(self, tmp_path, capsys):
        missing = tmp_path / "missing.md"
        binary = tmp_path / "binary.md"
        binary.write_bytes(b"\xff\xfe")

        assert main(["check-card", str(missing), str(binary)]) == 1

        lines = capsys.readouterr().err.splitlines()
        assert lines[0].startswith(f"card: {missing}: cannot be read: ")
        assert lines[1].startswith(f"card: {binary}: cannot be read: ")
        assert lines[2] == "2 problems found"

    def test_every_card_that_names_its_dataset_version_passes(self, tmp_path, capsys):
        good = tmp_path / "good.md"
        good.write_text(versioning.front_matter(None, ["europarl"]) + "\n# Model card\n", "utf-8")
        other = tmp_path / "other.md"
        other.write_text(versioning.front_matter(NAMED, []) + "\n# Model card\n", "utf-8")

        assert main(["check-card", str(good), str(other)]) == 0

        captured = capsys.readouterr()
        assert (
            captured.out
            == "OK: 2 model cards name the dataset version their model was trained on\n"
        )
        assert captured.err == ""

    def test_a_card_that_names_none_fails_with_why(self, tmp_path, capsys):
        good = tmp_path / "good.md"
        good.write_text(versioning.front_matter(None, ["europarl"]), "utf-8")
        bad = tmp_path / "bad.md"
        bad.write_text("# Model card: example\n", "utf-8")
        worse = tmp_path / "worse.md"
        worse.write_text("---\nparley-dataset: none\n---\n", "utf-8")

        assert main(["check-card", str(good), str(bad), str(worse)]) == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.splitlines() == [
            f"card: {bad}: the card has no front matter, so it names no dataset version",
            f"card: {worse}: `none` says that no Parley release was used, so `parley-sources` "
            "must list the sources the model was trained on",
            "2 problems found",
        ]
