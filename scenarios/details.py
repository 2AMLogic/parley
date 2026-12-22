"""Fill a card's details with invented values from checked-in lists; render them per language."""

from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from scenarios.card import LANGUAGES, NUMBER_MAX, NUMBER_MIN
from sources.datafiles import DataFileError, read_documents

LISTS_FILE = Path(__file__).resolve().parent / "lists.yml"

NAME = "name"
PHONE = "phone"
ADDRESS = "address"
DATE = "date"
TIME = "time"
AMOUNT = "amount"
CODE = "code"
NUMBER = "number"
KINDS = (NAME, PHONE, ADDRESS, DATE, TIME, AMOUNT, CODE, NUMBER)

DAYS_AHEAD = (1, 21)
HOURS = (8, 17)
MINUTES = (0, 15, 30, 45)
AMOUNT_CENTS = (100, 50000)
HOUSE_NUMBERS = (1, 9999)
CODE_LETTERS = "BCDFGHJKLMNPQRSTVWXYZ"
CODE_LENGTH = 3
NAME_TRIES = 50
LISTS = ("first_names", "last_names", "streets", "street_types", "cities")

WEEKDAYS = {
    "en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
    "es": ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"),
}
MONTHS = {
    "en": (
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ),
    "es": (
        "enero",
        "febrero",
        "marzo",
        "abril",
        "mayo",
        "junio",
        "julio",
        "agosto",
        "septiembre",
        "octubre",
        "noviembre",
        "diciembre",
    ),
}


class ListError(ValueError):
    """The lists of invented values are missing or malformed."""


@cache
def load_lists(path: Path = LISTS_FILE) -> dict[str, Any]:
    """The invented values details are drawn from, as read from ``path``."""
    try:
        documents = read_documents(Path(path))
    except DataFileError as error:
        raise ListError(f"lists.yml: {error}") from None
    lists = documents[0][1] if documents else {}
    for key in LISTS:
        if not lists.get(key):
            raise ListError(f"lists.yml: has no {key}")
    types = lists["street_types"]
    if sorted(types) != sorted(LANGUAGES) or len(set(map(len, types.values()))) != 1:
        raise ListError(
            "lists.yml: street_types needs one list of the same length for en and for es"
        )
    return lists


@dataclass(frozen=True)
class Detail:
    """One filled detail: its raw value, and its text in each language."""

    kind: str
    value: Any
    text: dict[str, str]


@dataclass(frozen=True)
class Fill:
    """Every detail of one card, filled once: the values both halves share."""

    card: str
    version: int
    details: dict[str, Detail]


def render(kind: str, value: Any, language: str) -> str:
    """``value`` of detail kind ``kind`` as a speaker of ``language`` reads it."""
    if kind == NAME:
        return f"{value['first']} {value['last']}"
    if kind == PHONE:
        return str(value)
    if kind == ADDRESS:
        street_type = load_lists()["street_types"][language][value["type"]]
        if language == "es":
            return f"{street_type} {value['street']} {value['number']}, {value['city']}"
        return f"{value['number']} {value['street']} {street_type}, {value['city']}"
    if kind == DATE:
        day = dt.date.fromisoformat(value)
        weekday = WEEKDAYS[language][day.weekday()]
        month = MONTHS[language][day.month - 1]
        return (
            f"{weekday}, {day.day} de {month}"
            if language == "es"
            else f"{weekday}, {month} {day.day}"
        )
    if kind == TIME:
        if language == "es":
            return str(value)
        hour = int(value[:2])
        return f"{hour if hour <= 12 else hour - 12}:{value[3:]} {'a.m.' if hour < 12 else 'p.m.'}"
    if kind == AMOUNT:
        cents = f"{value // 100}.{value % 100:02d}"
        return f"US${cents}" if language == "es" else f"${cents}"
    if kind in (CODE, NUMBER):
        return str(value)
    raise ValueError(f"unknown detail kind {kind!r}")


def _name(rng: random.Random, used: set[str]) -> dict[str, str]:
    lists = load_lists()
    value = {}
    for _ in range(NAME_TRIES):
        value = {"first": rng.choice(lists["first_names"]), "last": rng.choice(lists["last_names"])}
        if render(NAME, value, "en") not in used:
            break
    used.add(render(NAME, value, "en"))
    return value


def _draw(
    kind: str, spec: dict[str, Any], rng: random.Random, today: dt.date, used: set[str]
) -> Any:
    """One invented value of kind ``kind``, from ``rng``."""
    if kind == NAME:
        return _name(rng, used)
    if kind == PHONE:
        return f"555-01{rng.randint(0, 99):02d}"
    if kind == ADDRESS:
        lists = load_lists()
        return {
            "number": rng.randint(*HOUSE_NUMBERS),
            "street": rng.choice(lists["streets"]),
            "type": rng.randrange(len(lists["street_types"]["en"])),
            "city": rng.choice(lists["cities"]),
        }
    if kind == DATE:
        return (today + dt.timedelta(days=rng.randint(*DAYS_AHEAD))).isoformat()
    if kind == TIME:
        return f"{rng.randint(*HOURS):02d}:{rng.choice(MINUTES):02d}"
    if kind == AMOUNT:
        return rng.randint(*AMOUNT_CENTS)
    if kind == CODE:
        letters = "".join(rng.choice(CODE_LETTERS) for _ in range(CODE_LENGTH))
        return f"{letters}-{rng.randint(0, 999):03d}"
    if kind == NUMBER:
        return rng.randint(spec.get("min", NUMBER_MIN), spec.get("max", NUMBER_MAX))
    raise ValueError(f"unknown detail kind {kind!r}")


def fill(card: dict[str, Any], *, seed: int, today: dt.date | None = None) -> Fill:
    """Fill every declared detail of a validated ``card`` once, from ``seed``.

    Dates fall in the three weeks after ``today``. The same seed and ``today`` give the same fill.
    """
    rng = random.Random(seed)
    today = today or dt.date.today()
    used: set[str] = set()
    details = {}
    for key, spec in card["details"].items():
        kind = spec["kind"]
        value = _draw(kind, spec, rng, today, used)
        details[key] = Detail(kind, value, {lang: render(kind, value, lang) for lang in LANGUAGES})
    return Fill(card["id"], card["version"], details)


def record(filled: Fill) -> dict[str, Any]:
    """What a session keeps: the card, its version, each filled detail with its value and text."""
    return {
        "card": filled.card,
        "version": filled.version,
        "details": {
            key: {"kind": detail.kind, "value": detail.value, "text": dict(detail.text)}
            for key, detail in filled.details.items()
        },
    }


def person_names(kept: dict[str, Any] | Fill) -> dict[str, dict[str, str]]:
    """Every person a fill names, by detail key: the first name, the last name and both together.

    ``kept`` is the record a session keeps, as ``record()`` gives it or as it is read back from
    JSON. A ``Fill`` is read through its record.
    """
    if isinstance(kept, Fill):
        kept = record(kept)
    return {
        key: {
            "first": detail["value"]["first"],
            "last": detail["value"]["last"],
            "full": detail["text"]["en"],
        }
        for key, detail in kept["details"].items()
        if detail["kind"] == NAME
    }
