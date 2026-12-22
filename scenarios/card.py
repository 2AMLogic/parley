"""Load a cue card and check it against its schema and the rules that need more than one field."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Sequence
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, validators
from jsonschema.protocols import Validator

from sources.datafiles import YAML_SUFFIXES, DataFileError, read_documents

SCHEMA_FILE = Path(__file__).resolve().parent / "card.schema.json"
CARDS_DIR = Path(__file__).resolve().parent / "cards"

EXAMPLE = "example"
DRAFT = "draft"
PRODUCTION = "production"
STATUSES = (EXAMPLE, DRAFT, PRODUCTION)
ROLES = ("A", "B")
LANGUAGES = ("en", "es")
NUMBER_MIN = 1
NUMBER_MAX = 999

PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
BRACE = re.compile(r"[{}]")
KEY = re.compile(r"^[a-z][a-z0-9_]*$")
DIGIT_RUN = re.compile(r"[0-9][0-9 ()-]{5,}[0-9]")
FICTIONAL_PHONE = re.compile(r"^55501[0-9]{2}$")
PHONE_DIGITS = 7


class CardError(ValueError):
    """A card does not follow its format. ``problems`` lists every problem found."""

    def __init__(self, problems: Sequence[str]):
        super().__init__("\n".join(problems))
        self.problems = list(problems)


@cache
def load_schema() -> dict[str, Any]:
    """The card format, as read from ``card.schema.json``."""
    with SCHEMA_FILE.open(encoding="utf-8") as handle:
        return json.load(handle)


def _whole_number(_checker: Any, value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# JSON Schema takes 101.0 for an integer. A card's whole numbers are drawn from and kept as they
# are written, so the check takes only a number written without a decimal point.
_CardValidator = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine("integer", _whole_number),
)


@cache
def _validator() -> Validator:
    return _CardValidator(load_schema())


def _label(path: Path) -> str:
    path = Path(path)
    if path.is_relative_to(Path.cwd()):
        return str(path.relative_to(Path.cwd()))
    return str(path)


def schema_problems(document: Any, label: str = "card") -> list[str]:
    """Problems that keep ``document`` from being a card, each naming its location."""
    errors = _validator().iter_errors(document)
    return sorted(f"{label}: {error.json_path}: {error.message}" for error in errors)


def _texts(card: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """Every piece of card text with its location: the setting, what each role reads, each label."""
    yield "$.setting", card["setting"]
    for role, spec in card["roles"].items():
        yield f"$.roles.{role}.goal", spec["goal"]
        for index, line in enumerate(spec["constraints"]):
            yield f"$.roles.{role}.constraints[{index}]", line
    for key, detail in card["details"].items():
        for language, text in detail["label"].items():
            yield f"$.details.{key}.label.{language}", text


def rule_problems(card: dict[str, Any], label: str = "card") -> list[str]:
    """Problems a card with a clean schema still has: a leak, a dangling reference, unchecked text.

    Call it on a document that has no schema problems: it reads the fields the schema requires.
    """
    at = f"{label}: "
    problems = []
    details = card["details"]

    status, written, checked = card["status"], card.get("written_by"), card.get("checked_by")
    if status == PRODUCTION:
        if not written or not checked:
            problems.append(
                f"{at}$.status: a production card names its writer in written_by "
                "and its checker in checked_by"
            )
        elif written == checked:
            problems.append(
                f"{at}$.checked_by: must be another person than written_by: "
                "a second writer checks the text"
            )
    elif status == DRAFT:
        if not written:
            problems.append(f"{at}$.status: a draft names its writer in written_by")
        if checked:
            problems.append(
                f"{at}$.checked_by: a draft has not been checked; "
                "set status to production once it is"
            )
    elif written or checked:
        problems.append(
            f"{at}$.status: an example card is a placeholder with no writer or checker of its own; "
            "a paid writer's text is a draft or a production card"
        )

    for key, detail in details.items():
        if detail["kind"] == "number" and detail.get("min", NUMBER_MIN) > detail.get(
            "max", NUMBER_MAX
        ):
            problems.append(f"{at}$.details.{key}: min is greater than max")

    readers: dict[str, list[tuple[str, str]]] = {key: [] for key in details}
    for role, spec in card["roles"].items():
        for key in spec["details"]:
            if key not in details:
                problems.append(
                    f"{at}$.roles.{role}.details: '{key}' names no detail declared under details"
                )
            else:
                readers[key].append((role, spec["language"]))
    for key, who in readers.items():
        if not who:
            problems.append(
                f"{at}$.details.{key}: no role may see this detail; list it under a role's "
                "details or remove it"
            )
        for role, language in who:
            if language not in details[key]["label"]:
                problems.append(
                    f"{at}$.details.{key}.label: role {role} may see this detail and speaks "
                    f"{language}, "
                    f"so it needs a {language} label"
                )

    for role, spec in card["roles"].items():
        may_see = set(spec["details"])
        texts = [("goal", spec["goal"])]
        texts += [(f"constraints[{index}]", line) for index, line in enumerate(spec["constraints"])]
        for field, text in texts:
            where = f"{at}$.roles.{role}.{field}"
            for match in PLACEHOLDER.finditer(text):
                name = match.group(1)
                if not KEY.match(name):
                    problems.append(
                        f"{where}: '{{{name}}}' is not a detail reference; write a detail's key "
                        "in braces, "
                        "such as {guest_name}"
                    )
                elif name not in details:
                    problems.append(f"{where}: '{{{name}}}' names no detail declared under details")
                elif name not in may_see:
                    problems.append(
                        f"{where}: role {role} may not see '{name}', so its text cannot use it; "
                        "add it to the role's details"
                    )
            if BRACE.search(PLACEHOLDER.sub("", text)):
                problems.append(
                    f"{where}: holds a brace that does not open or close a detail reference; "
                    "write one key in one pair of braces, such as {guest_name}"
                )

    unfilled = [("$.setting", "the setting", card["setting"])]
    unfilled += [
        (f"$.details.{key}.label.{language}", "a label", text)
        for key, detail in details.items()
        for language, text in detail["label"].items()
    ]
    for where, what, text in unfilled:
        if BRACE.search(text):
            problems.append(
                f"{at}{where}: holds a brace, and {what} takes no detail reference; "
                "only a role's goal and constraints refer to a detail"
            )

    for where, text in _texts(card):
        if text != text.strip():
            problems.append(
                f"{at}{where}: begins or ends with white space; "
                "write >- rather than > for a folded block"
            )
        if "@" in text:
            problems.append(
                f"{at}{where}: holds an email address; an invented detail is declared under "
                "details, "
                "never typed into text"
            )
        for run in DIGIT_RUN.findall(text):
            digits = re.sub(r"[^0-9]", "", run)
            if len(digits) >= PHONE_DIGITS and not FICTIONAL_PHONE.match(digits):
                problems.append(
                    f"{at}{where}: holds the digit run '{run}', which could be a phone number; "
                    "declare a phone or a date detail instead of typing one"
                )
    return problems


def validate(document: Any, label: str = "card") -> list[str]:
    """Every problem that keeps ``document`` from being a card."""
    problems = schema_problems(document, label)
    if not problems:
        problems = rule_problems(document, label)
    return problems


def _read(path: Path) -> tuple[Any, str | None]:
    """The YAML value ``path`` holds, or a problem that says why it could not be read."""
    try:
        documents = read_documents(Path(path))
    except DataFileError as error:
        return None, f"{_label(path)}: {error}"
    if not documents:
        return None, f"{_label(path)}: holds no card"
    if len(documents) > 1:
        return None, f"{_label(path)}: holds {len(documents)} YAML documents; a card file holds one"
    return documents[0][1], None


def load_card(path: Path) -> dict[str, Any]:
    """The validated card in the file ``path``. ``CardError`` lists every problem it has."""
    document, problem = _read(path)
    problems = [problem] if problem else validate(document, _label(path))
    if problems:
        raise CardError(problems)
    return document


def _card_files(path: Path) -> list[Path]:
    if path.is_dir():
        return sorted(
            file for file in path.iterdir() if file.is_file() and file.suffix in YAML_SUFFIXES
        )
    return [path]


def read_cards(paths: Sequence[Path]) -> list[dict[str, Any]]:
    """The validated cards in the files and directories named, in id order.

    Every file is read before anything is reported; two files giving the same id is a problem.
    """
    files = [file for path in paths for file in _card_files(Path(path))]
    cards: dict[str, list[dict[str, Any]]] = {}
    problems = []
    for file in files:
        document, problem = _read(file)
        if problem:
            problems.append(problem)
            continue
        found = validate(document, _label(file))
        problems.extend(found)
        if not found:
            cards.setdefault(document["id"], []).append(document)
    for card_id, group in sorted(cards.items()):
        if len(group) > 1:
            problems.append(
                f"card {card_id} is given by {len(group)} files; each id belongs to one card"
            )
    if problems:
        raise CardError(problems)
    return [cards[card_id][0] for card_id in sorted(cards)]


def load_cards(directory: Path = CARDS_DIR) -> list[dict[str, Any]]:
    """The validated cards in ``directory``, in id order."""
    return read_cards([Path(directory)])
