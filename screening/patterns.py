"""The personal-data rules: phone numbers, emails, street addresses, ID-like numbers and names.

Every rule is written here and reads text alone. A rule matches a span of text and names its
category; what a match means is for a reviewer to decide (``docs/screening.md``).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from typing import Any

from scenarios.details import MONTHS, WEEKDAYS, person_names

PHONE = "phone"
EMAIL = "email"
ADDRESS = "address"
ID_NUMBER = "id_number"
NAME = "name"
CATEGORIES = (EMAIL, ADDRESS, PHONE, ID_NUMBER, NAME)
PHONE_LENGTHS = (7, 10, 11)
ID_MIN_DIGITS = 5
CODE_MIN_DIGITS = 3

WORD = re.compile(r"(?<!\w)[^\W\d_]+(?:['’-][^\W\d_]+)*(?!\w)")
QUOTES = "\"'“”‘’«»()[]"
BOUNDARY = ".!?…:;"
CURRENCY = "$€£"


@dataclass(frozen=True)
class Match:
    """A span of text a rule matched: ``[start, end)`` in characters, and the rule's category."""

    category: str
    start: int
    end: int


def _fold(word: str) -> str:
    """``word`` without its accents, case, apostrophes or possessive, for telling names apart."""
    word = re.sub(r"['’]s$", "", word).replace("'", "").replace("’", "")
    plain = "".join(
        c for c in unicodedata.normalize("NFD", word) if unicodedata.category(c) != "Mn"
    )
    return plain.casefold()


def allowed_names(kept: dict[str, Any] | None) -> frozenset[str]:
    """Every name a session's saved fill gives its speakers, folded as ``screen_text`` does.

    ``kept`` is the record the session kept, as ``scenarios.details.record()`` gives it.
    """
    if not kept:
        return frozenset()
    names = set()
    for person in person_names(kept).values():
        for part in person.values():
            names.update(_fold(word) for word in WORD.findall(part))
    return frozenset(names)


# Email addresses, written and spoken: "dot" or "point" in English, "punto" and "arroba" in Spanish.
EMAIL_PATTERN = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
SPOKEN_EMAIL = re.compile(
    r"(?<!\w)[\w-]+(?:\s+(?:dot|point|punto)\s+[\w-]+)*\s+(?:at|arroba)\s+[\w-]+(?:\s+(?:dot|punto)\s+[\w-]+)+",
    re.IGNORECASE,
)


def _emails(text: str) -> list[Match]:
    return [
        Match(EMAIL, found.start(), found.end())
        for pattern in (EMAIL_PATTERN, SPOKEN_EMAIL)
        for found in pattern.finditer(text)
    ]


# Numbers written with digits. A run is digits joined by spaces, dots or hyphens, with an optional
# country code or bracketed area code in front. Dates, prices, year ranges and money are left alone.
DIGIT_RUN = re.compile(
    r"(?<![\w+.(-])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?)?\d(?:[\s.-]?\d)+(?!\w)"
)
DATE_SHAPES = (
    re.compile(r"\d{1,2}[.-]\d{1,2}([.-]\d{2,4})?"),
    re.compile(r"\d{4}[.-]\d{1,2}[.-]\d{1,2}"),
)
YEAR_RANGE = re.compile(r"(19|20)\d{2}\s*-\s*(19|20)\d{2}")
PRICE = re.compile(r"\d+\.\d{2}")
CODE = re.compile(r"(?<![\w-])[A-Za-z\d-]*\d[A-Za-z\d-]*")


def _number_category(digits: str, has_country_code: bool = False) -> str | None:
    if has_country_code or len(digits) in PHONE_LENGTHS:
        return PHONE
    return ID_NUMBER if len(digits) >= ID_MIN_DIGITS else None


def _digit_numbers(text: str) -> list[Match]:
    found = []
    for run in DIGIT_RUN.finditer(text):
        written = run.group(0)
        before = text[: run.start()].rstrip()
        if before and before[-1] in CURRENCY:
            continue
        if PRICE.fullmatch(written) or YEAR_RANGE.fullmatch(written):
            continue
        if any(shape.fullmatch(written) for shape in DATE_SHAPES):
            continue
        category = _number_category(re.sub(r"\D", "", written), written.startswith("+"))
        if category:
            found.append(Match(category, run.start(), run.end()))
    return found


# Numbers spoken as words. A group is number words joined by spaces, commas, hyphens or "y" and
# "and", read as the digits its words name: "quinientos cincuenta y cinco" is 555 and "fifty-five"
# is 55. English and Spanish words are both known, so a number can be said in either language.
_DIGITS = {
    "zero": "0",
    "oh": "0",
    "nought": "0",
    "nil": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "cero": "0",
    "uno": "1",
    "una": "1",
    "dos": "2",
    "tres": "3",
    "cuatro": "4",
    "cinco": "5",
    "seis": "6",
    "siete": "7",
    "ocho": "8",
    "nueve": "9",
}
_TEENS = {
    "ten": "10",
    "eleven": "11",
    "twelve": "12",
    "thirteen": "13",
    "fourteen": "14",
    "fifteen": "15",
    "sixteen": "16",
    "seventeen": "17",
    "eighteen": "18",
    "nineteen": "19",
    "diez": "10",
    "once": "11",
    "doce": "12",
    "trece": "13",
    "catorce": "14",
    "quince": "15",
    "dieciséis": "16",
    "dieciseis": "16",
    "diecisiete": "17",
    "dieciocho": "18",
    "diecinueve": "19",
    "veinte": "20",
    "veintiuno": "21",
    "veintiún": "21",
    "veintiun": "21",
    "veintidós": "22",
    "veintidos": "22",
    "veintitrés": "23",
    "veintitres": "23",
    "veinticuatro": "24",
    "veinticinco": "25",
    "veintiséis": "26",
    "veintiseis": "26",
    "veintisiete": "27",
    "veintiocho": "28",
    "veintinueve": "29",
}
_TENS = {
    "twenty": "2",
    "thirty": "3",
    "forty": "4",
    "fifty": "5",
    "sixty": "6",
    "seventy": "7",
    "eighty": "8",
    "ninety": "9",
    "treinta": "3",
    "cuarenta": "4",
    "cincuenta": "5",
    "sesenta": "6",
    "setenta": "7",
    "ochenta": "8",
    "noventa": "9",
}
_HUNDREDS = {
    "cien": "1",
    "ciento": "1",
    "doscientos": "2",
    "trescientos": "3",
    "cuatrocientos": "4",
    "quinientos": "5",
    "seiscientos": "6",
    "setecientos": "7",
    "ochocientos": "8",
    "novecientos": "9",
}
_NUMBER_WORDS: dict[str, tuple[str, str]] = {}
for _table, _kind in (
    (_DIGITS, "digit"),
    (_TEENS, "teen"),
    (_TENS, "tens"),
    (_HUNDREDS, "hundreds"),
):
    for _word, _value in _table.items():
        _NUMBER_WORDS[_word] = (_kind, _value)
_NUMBER_WORDS.update(
    {"hundred": ("hundred", ""), "thousand": ("thousand", ""), "mil": ("thousand", "")}
)
NUMBER_WORD = re.compile(
    "(?<!\\w)(" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + ")(?!\\w)", re.IGNORECASE
)
NUMBER_GAP = re.compile(r"[\s,;-]*(?:(?:y|and)[\s,;-]*)?")
REPEATS = {"double": 2, "triple": 3}
REPEAT = re.compile(r"(?<!\w)(double|triple)(?!\w)", re.IGNORECASE)


def _spoken_digits(atoms: list[tuple[str, str]]) -> str:
    """The digits a group of number words names, read as they are spoken: "fifty-five" is 55."""
    digits = ""
    for index, (kind, value) in enumerate(atoms):
        following = atoms[index + 1] if index + 1 < len(atoms) else None
        if kind in ("digit", "teen"):
            digits += value
        elif kind == "tens":
            digits += value if following and following[0] == "digit" else value + "0"
        elif kind == "hundreds":
            if following and following[0] == "tens":
                digits += value
            elif following and following[0] in ("digit", "teen"):
                digits += value + "0"
            else:
                digits += value + "00"
        elif kind == "hundred":
            digits += "1" if not digits else ""
            if following and following[0] in ("digit", "teen"):
                digits += "0"
            elif not (following and following[0] == "tens"):
                digits += "00"
        elif kind == "thousand":
            digits += "000" if digits else "1000"
    return digits


def _spoken_numbers(text: str) -> list[Match]:
    words = []
    for pattern, kind in ((NUMBER_WORD, "number"), (REPEAT, "repeat")):
        words += [
            (found.start(), found.end(), found.group(1).lower(), kind)
            for found in pattern.finditer(text)
        ]
    words.sort()
    groups: list[list[tuple[int, int, str, str]]] = []
    for word in words:
        if groups and NUMBER_GAP.fullmatch(text[groups[-1][-1][1] : word[0]]):
            groups[-1].append(word)
        else:
            groups.append([word])
    found = []
    for group in groups:
        atoms: list[tuple[str, str]] = []
        index = 0
        while index < len(group):
            _, _, word, kind = group[index]
            if kind == "repeat":
                following = (
                    _NUMBER_WORDS.get(group[index + 1][2]) if index + 1 < len(group) else None
                )
                if following and following[0] == "digit":
                    atoms.append(("digit", following[1] * REPEATS[word]))
                    index += 1
            else:
                atoms.append(_NUMBER_WORDS[word])
            index += 1
        category = _number_category(_spoken_digits(atoms))
        if category:
            found.append(Match(category, group[0][0], group[-1][1]))
    return found


def _codes(text: str) -> list[Match]:
    """Codes that mix letters and digits, such as a passport number or a booking reference."""
    found = []
    for token in CODE.finditer(text):
        letters = sum(character.isalpha() for character in token.group(0))
        digits = sum(character.isdigit() for character in token.group(0))
        if letters and digits >= CODE_MIN_DIGITS:
            found.append(Match(ID_NUMBER, token.start(), token.end()))
    return found


# Street addresses: a house number before a street in English, after it in Spanish.
EN_STREET_TYPES = (
    "street|st|avenue|ave|road|rd|lane|ln|drive|dr|boulevard|blvd|court|ct|place|pl|terrace|ter"
    "|way|circle|cir|parkway|pkwy|highway|hwy|square|sq|crescent|close|row|walk|grove|hill|village"
    "|crossing|curve|loop|path|trail|bend|heights|junction|estate|gardens|green|view|vale|mill|bank"
    "|meadow|rise|alley|bridge|causeway"
)
UNIT = r"(?:,?\s+(?:apt|apartment|unit|suite|ste|floor|fl)\.?\s*[\w-]+)?"
CITY = r"(?:\s*,\s*(?-i:[A-Z])[^\W\d_]+(?:\s+(?-i:[A-Z])[^\W\d_]+)?)?"
EN_ADDRESS = re.compile(
    rf"(?<![\w-])\d{{1,6}}(?P<name>(?:\s+[^\W\d_]+[.'’]?){{1,4}})\s+(?:{EN_STREET_TYPES})\b{UNIT}{CITY}",
    re.IGNORECASE,
)
ES_STREET_TYPES = (
    "calle|avenida|avda|camino|pasaje|paseo|plaza|carretera|ronda|traves[ií]a|carrera|diagonal"
    "|rambla|callej[oó]n|glorieta|v[ií]a|autov[ií]a|bulevar"
)
ES_ADDRESS = re.compile(
    rf"\b(?:{ES_STREET_TYPES})(?P<name>(?:\s+[^\W\d_]+[.'’]?){{0,4}})"
    r"\s+(?:n[uú]mero|n[oº°]\.?|no\.)?\s*\d{1,5}\b" + CITY,
    re.IGNORECASE,
)
PO_BOX = re.compile(r"\b(?:p\.?\s?o\.?\s)?box\s+\d{1,6}\b", re.IGNORECASE)
# Words that cannot be part of a street name: "5 miles down the road" is not an address. A Spanish
# street name keeps its articles and prepositions ("Calle del Carmen"), so only the words that would
# make it a sentence are refused there.
NOT_STREET_NAMES = {
    "the",
    "a",
    "an",
    "of",
    "at",
    "on",
    "in",
    "to",
    "and",
    "or",
    "my",
    "your",
    "our",
    "their",
    "his",
    "her",
    "its",
    "this",
    "that",
    "these",
    "those",
    "down",
    "up",
    "along",
    "off",
    "out",
    "into",
    "from",
    "with",
    "by",
    "for",
    "near",
    "past",
    "over",
    "under",
    "through",
    "around",
    "back",
    "is",
    "was",
    "are",
    "were",
    "miles",
    "mile",
    "minutes",
    "minute",
    "blocks",
    "block",
    "hours",
    "hour",
    "days",
    "day",
    "times",
    "time",
    "dollars",
    "dollar",
    "percent",
    "degrees",
    "points",
    "steps",
    "feet",
    "foot",
    "yards",
    "meter",
    "meters",
    "metres",
    "kms",
}
NOT_SPANISH_STREET_NAMES = {
    "que",
    "va",
    "es",
    "esta",
    "está",
    "hay",
    "y",
    "o",
    "a",
    "en",
    "por",
    "para",
    "con",
    "sin",
    "kilómetros",
    "minutos",
    "manzanas",
    "cuadras",
    "horas",
    "días",
}


def _address(found: re.Match, refused: Collection[str]) -> Match | None:
    if any(_fold(word) in refused for word in WORD.findall(found.group("name"))):
        return None
    return Match(ADDRESS, found.start(), found.end())


def _addresses(text: str) -> list[Match]:
    found = []
    for pattern, refused in (
        (EN_ADDRESS, NOT_STREET_NAMES),
        (ES_ADDRESS, NOT_SPANISH_STREET_NAMES),
    ):
        found += [match for hit in pattern.finditer(text) if (match := _address(hit, refused))]
    found += [Match(ADDRESS, hit.start(), hit.end()) for hit in PO_BOX.finditer(text)]
    return found


# Names: capitalised words that are not among the names of the session's own card. A name is two or
# more capitalised words together, or one capitalised word that does not start a sentence. A title
# such as "Dr" is dropped from the front when another word follows it.
TITLES = {
    "mr",
    "mrs",
    "ms",
    "miss",
    "sir",
    "madam",
    "dr",
    "prof",
    "professor",
    "señor",
    "senor",
    "señora",
    "senora",
    "señorita",
    "senorita",
    "sr",
    "sra",
    "srta",
    "don",
    "doña",
    "dona",
    "dra",
    "doctor",
    "doctora",
    "lic",
    "licenciado",
    "licenciada",
    "ing",
    "ingeniero",
    "ingeniera",
}
LINKS = {
    "de",
    "del",
    "la",
    "las",
    "los",
    "di",
    "da",
    "dos",
    "du",
    "van",
    "von",
    "der",
    "den",
    "le",
    "al",
    "bin",
    "ben",
    "san",
    "santa",
    "st",
}
NOT_NAMES = {
    "god",
    "dios",
    "english",
    "spanish",
    "inglés",
    "ingles",
    "español",
    "espanol",
    "american",
    "mexican",
    "canadian",
    "cuban",
    "british",
    "latino",
    "latina",
    "hispanic",
    "christmas",
    "thanksgiving",
    "halloween",
    "easter",
    "hanukkah",
    "ramadan",
} | {name.lower() for names in (*WEEKDAYS.values(), *MONTHS.values()) for name in names}
# Pronouns and the words a sentence starts with, with every ending an apostrophe can bring: a
# capitalised "That's" or "We're" is never a name.
NOT_NAMES |= {
    word + ending
    for word in (
        "i",
        "you",
        "he",
        "she",
        "it",
        "we",
        "they",
        "that",
        "there",
        "this",
        "these",
        "those",
        "what",
        "which",
        "who",
        "how",
        "where",
        "when",
        "why",
        "let",
        "everyone",
        "someone",
        "anyone",
        "nobody",
        "everybody",
        "somebody",
        "anybody",
        "something",
        "anything",
        "everything",
        "nothing",
        "thanks",
        "and",
        "but",
        "so",
        "or",
    )
    for ending in ("", "s", "t", "re", "ve", "ll", "d", "m")
}


def _word_kind(word: str) -> str | None:
    key = _fold(word)
    if word[0].isupper() and not word.isupper() and key not in NOT_NAMES:
        return "name"
    if word.islower() and key in LINKS:
        return "link"
    return None


def _joins(gap: str, previous: re.Match) -> bool:
    """Whether a word after ``gap`` continues the run ``previous`` is the last word of."""
    if gap.isspace():
        return True
    return bool(re.fullmatch(r"\.\s*", gap)) and _fold(previous.group(0)) in TITLES


def _sentence_start(text: str, pos: int) -> bool:
    """Whether a word at ``pos`` is the first word of a sentence. A title's dot does not end one."""
    index = pos
    while index and (text[index - 1].isspace() or text[index - 1] in QUOTES):
        if text[index - 1] == "\n":
            return True
        index -= 1
    if index == 0:
        return True
    if text[index - 1] not in BOUNDARY:
        return False
    if text[index - 1] != ".":
        return True
    before = list(WORD.finditer(text, 0, index - 1))
    return not (before and _fold(before[-1].group(0)) in TITLES)


def _names(text: str, allowed: Collection[str]) -> Iterator[Match]:
    runs: list[list[tuple[re.Match, str]]] = []
    current: list[tuple[re.Match, str]] = []
    for found in WORD.finditer(text):
        kind = _word_kind(found.group(0))
        if kind is None:
            runs.append(current)
            current = []
            continue
        if current and not _joins(text[current[-1][0].end() : found.start()], current[-1][0]):
            runs.append(current)
            current = []
        current.append((found, kind))
    runs.append(current)
    for run in runs:
        words = [found for found, kind in run if kind == "name"]
        while len(words) > 1 and _fold(words[0].group(0)) in TITLES:
            words.pop(0)
        if not words or (len(words) == 1 and _sentence_start(text, words[0].start())):
            continue
        if all(_fold(found.group(0)) in allowed for found in words):
            continue
        end = words[-1].end()
        if re.search(r"['’]s$", words[-1].group(0)):
            end -= 2
        yield Match(NAME, words[0].start(), end)


def screen_text(text: str, allowed: Collection[str] = ()) -> list[Match]:
    """Every span of ``text`` a rule matches, in text order.

    ``allowed`` is ``allowed_names(kept)`` for the session: a name among them is not flagged. Only
    the name rule looks at the card. Where two matches overlap, the one first in ``CATEGORIES`` is
    kept.
    """
    numbers = _digit_numbers(text) + _spoken_numbers(text) + _codes(text)
    found: dict[str, list[Match]] = {
        EMAIL: _emails(text),
        ADDRESS: _addresses(text),
        PHONE: [match for match in numbers if match.category == PHONE],
        ID_NUMBER: [match for match in numbers if match.category == ID_NUMBER],
        NAME: list(_names(text, allowed)),
    }
    kept = []
    for category in CATEGORIES:
        for match in sorted(found[category], key=lambda m: (m.start, -m.end)):
            if not any(match.start < other.end and other.start < match.end for other in kept):
                kept.append(match)
    return sorted(kept, key=lambda m: m.start)
