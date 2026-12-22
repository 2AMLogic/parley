"""The committed example cards, and helpers that change a copy of one or write it to disk."""

import copy
from pathlib import Path

import yaml

from scenarios.card import CARDS_DIR, load_card

REPO = Path(__file__).resolve().parents[2]
EXAMPLE_IDS = ("front-desk-checkin", "lost-property", "pharmacy-pickup")


def card(card_id="pharmacy-pickup"):
    """A validated copy of a committed example card."""
    return load_card(CARDS_DIR / f"{card_id}.yml")


def at(document, path):
    """The value at ``path``, a list of keys and indexes such as ``("roles", "A", "goal")``."""
    for step in path:
        document = document[step]
    return document


def changed(document, *mutations):
    """A copy of ``document`` with the ``(path, field, value)`` triples of ``mutations`` applied."""
    copied = copy.deepcopy(document)
    for path, field, value in mutations:
        at(copied, path)[field] = value
    return copied


def without(document, path, field):
    """A deep copy of ``document`` with ``field`` removed from the object at ``path``."""
    copied = copy.deepcopy(document)
    del at(copied, path)[field]
    return copied


def dump(document):
    return yaml.safe_dump(document, allow_unicode=True, sort_keys=False)


def write(root, relative, text):
    """Write ``text`` to ``relative`` under ``root`` and return the path."""
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def json_path(path):
    """The location of ``path`` in a document, as the validator writes it: ``$.roles[A].goal``."""
    return "$" + "".join(f"[{step}]" if isinstance(step, int) else f".{step}" for step in path)
