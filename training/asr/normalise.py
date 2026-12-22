"""One text normalisation for training labels and for scoring.

Whatever the language, the same function prepares a transcript before it becomes a label or is
compared with a hypothesis. ``normalise`` keeps letters, spells numbers as words and drops
everything else, so a score never depends on punctuation or on case.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from functools import partial

LANGUAGES = ("en", "es")

LETTERS = {
    "en": frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ'"),
    "es": frozenset("abcdefghijklmnopqrstuvwxyzáéíóúüñ"),
}

CURLY_APOSTROPHE = re.compile(r"(?<=[^\W\d_])[’ʼ](?=[^\W\d_])")
NUMBER = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)*)(?:st|nd|rd|th)?(?!\d)(?![.,]\d)", re.IGNORECASE)

# Only well-formed grouping and decimal separators belong to one number. Other sequences,
# including dates and section numbers, are read as separate cardinal numbers.
EN_NUMBER = re.compile(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?")
ES_NUMBER = re.compile(r"(?:\d+|\d{1,3}(?:\.\d{3})+)(?:,\d+)?")

EN_UNITS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen"
).split()
EN_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
EN_SCALES = ((10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (10**3, "thousand"))
EN_ORDINALS = {"1st": "first", "2nd": "second", "3rd": "third"}

ES_UNITS = (
    "cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince "
    "dieciséis diecisiete dieciocho diecinueve"
).split()
ES_TWENTIES = (
    "veintiuno veintidós veintitrés veinticuatro veinticinco veintiséis veintisiete veintiocho "
    "veintinueve"
).split()
ES_TENS = "veinte treinta cuarenta cincuenta sesenta setenta ochenta noventa".split()
ES_HUNDREDS = (
    "ciento doscientos trescientos cuatrocientos quinientos seiscientos setecientos ochocientos "
    "novecientos"
).split()
ES_SCALES = ((10**12, "billón", "billones"), (10**6, "millón", "millones"))

FOLDED_CHARACTERS = str.maketrans({"ß": "ss", "º": "", "ª": ""})

SYMBOL_WORDS = {"en": {"%": " percent ", "&": " and "}, "es": {"%": " por ciento ", "&": " y "}}

Spell = Callable[[re.Match], str]


def _with_tail(head: str, rest: int, cardinal: Callable[[int], str]) -> str:
    return f"{head} {cardinal(rest)}" if rest else head


def _cardinal_en(number: int) -> str:
    if number < 20:
        return EN_UNITS[number]
    if number < 100:
        tens, unit = divmod(number, 10)
        return _with_tail(EN_TENS[tens - 2], unit, _cardinal_en)
    if number < 1000:
        hundreds, rest = divmod(number, 100)
        return _with_tail(f"{EN_UNITS[hundreds]} hundred", rest, _cardinal_en)
    for value, word in EN_SCALES:
        if number >= value:
            high, rest = divmod(number, value)
            return _with_tail(f"{_cardinal_en(high)} {word}", rest, _cardinal_en)
    raise ValueError(number)


def _cardinal_es(number: int, before_mil: bool = False) -> str:
    if number == 100:
        return "cien"
    if number < 20:
        if before_mil and number == 1:
            return "un"
        return ES_UNITS[number]
    if 20 < number < 30:
        if before_mil and number == 21:
            return "veintiún"
        return ES_TWENTIES[number - 21]
    if number < 100:
        tens, unit = divmod(number, 10)
        if not unit:
            return ES_TENS[tens - 2]
        unit_word = "un" if before_mil and unit == 1 else ES_UNITS[unit]
        return f"{ES_TENS[tens - 2]} y {unit_word}"
    if number < 1000:
        hundreds, rest = divmod(number, 100)
        return _with_tail(
            ES_HUNDREDS[hundreds - 1], rest, partial(_cardinal_es, before_mil=before_mil)
        )
    if number < 10**6:
        thousands, rest = divmod(number, 1000)
        head = "mil" if thousands == 1 else f"{_cardinal_es(thousands, before_mil=True)} mil"
        return _with_tail(head, rest, partial(_cardinal_es, before_mil=before_mil))
    for value, singular, plural in ES_SCALES:
        if number >= value:
            high, rest = divmod(number, value)
            head = "un" if high == 1 else _cardinal_es(high, before_mil=True)
            word = singular if high == 1 else plural
            return _with_tail(f"{head} {word}", rest, _cardinal_es)
    raise ValueError(number)


def _spell_en(match: re.Match) -> str:
    digits = match.group(1)
    if not EN_NUMBER.fullmatch(digits):
        words = " ".join(_cardinal_en(int(part)) for part in re.split(r"[.,]", digits))
        return f" {words} "
    whole, _, decimal = digits.replace(",", "").partition(".")
    number = int(whole)
    if "," not in digits and 1100 <= number < 2100 and 10 <= number % 100 < 100:
        words = f"{_cardinal_en(number // 100)} {_cardinal_en(number % 100)}"
    else:
        words = _cardinal_en(number)
    words = EN_ORDINALS.get(match.group().lower(), words)
    if decimal:
        words += " point " + " ".join(EN_UNITS[int(digit)] for digit in decimal)
    return f" {words} "


def _spell_es(match: re.Match) -> str:
    digits = match.group(1)
    if not ES_NUMBER.fullmatch(digits):
        words = " ".join(_cardinal_es(int(part)) for part in re.split(r"[.,]", digits))
        return f" {words} "
    whole, _, decimal = digits.replace(".", "").partition(",")
    words = _cardinal_es(int(whole))
    if decimal:
        words += " coma " + " ".join(ES_UNITS[int(digit)] for digit in decimal)
    return f" {words} "


class Normaliser:
    """The normaliser of one language. Calling it returns the normalised text."""

    def __init__(self, language: str) -> None:
        if language not in LANGUAGES:
            raise ValueError(f"{language!r} has no normaliser; one of {', '.join(LANGUAGES)}")
        self.language = language
        self.letters = LETTERS[language]
        self._upper = language == "en"
        self._spell: Spell = _spell_en if self._upper else _spell_es

    def __call__(self, text: str) -> str:
        text = unicodedata.normalize("NFKC", text.translate(FOLDED_CHARACTERS))
        text = CURLY_APOSTROPHE.sub("'", text)
        text = NUMBER.sub(self._spell, text)
        for symbol, word in SYMBOL_WORDS[self.language].items():
            text = text.replace(symbol, word)
        out = []
        for character in text:
            if character.isspace():
                out.append(" ")
            elif character == "'":
                out.append("'" if self._upper else "")
            else:
                out.append(self._letters_of(character))
        return " ".join("".join(out).split())

    def _letters_of(self, character: str) -> str:
        cased = character.upper() if self._upper else character.lower()
        if cased in self.letters:
            return cased
        kept = []
        for base in unicodedata.normalize("NFKD", cased):
            if not unicodedata.category(base).startswith("L"):
                continue
            mapped = base.upper() if self._upper else base.lower()
            if mapped in self.letters:
                kept.append(mapped)
        return "".join(kept) or " "

    def describe(self) -> str:
        """The rule in words, for a results file or a model card."""
        if self._upper:
            return (
                "Unicode NFKC; curly apostrophes between letters become '; digits are read as "
                "cardinal numbers (a year from 1110 to 2099 as two two-digit numbers, '.' as a "
                "decimal point, ',' as a thousands separator); other punctuated number sequences "
                "are read as separate cardinal numbers. '%' reads 'percent', '&' reads "
                "'and', 1st/2nd/3rd read first/second/third and any other ordinal suffix is "
                "dropped; letters are upper-cased and lose their accents, and everything but "
                "A-Z, ' and spaces becomes a space; whitespace is collapsed."
            )
        return (
            "Unicode NFKC; digits are read as cardinal numbers ('.' as a thousands separator, "
            "',' as a decimal point); other punctuated number sequences are read as separate "
            "cardinal numbers. '%' reads 'por ciento', '&' reads 'y' and ordinal markers "
            "are dropped; letters are lower-cased, accented Spanish letters are kept, other "
            "letters lose their accents. Straight apostrophes and curly apostrophes between "
            "letters are dropped. Remaining characters outside a-z and áéíóúüñ become spaces, "
            "and whitespace is collapsed."
        )


def normalise(text: str, language: str) -> str:
    """``text`` in the one normal form of ``language``."""
    return Normaliser(language)(text)
