"""What one role sees of a filled card: its own language, goal, rules and permitted details."""

from __future__ import annotations

from typing import Any

from scenarios.card import PLACEHOLDER, PRODUCTION
from scenarios.details import Fill

CHECKED_ONLY = (
    "card {card} is {status}: only a production card is shown in a recorded session; "
    "pass allow_unchecked=True for a preview or a test"
)


class UncheckedCardError(ValueError):
    """A role was to be shown a card whose text no second paid writer has checked."""


def half(
    card: dict[str, Any], filled: Fill, role: str, *, allow_unchecked: bool = False
) -> dict[str, Any]:
    """The half of a filled ``card`` that ``role`` sees, and nothing of the other role.

    A draft or an example card is refused unless ``allow_unchecked`` is set, so an unchecked text
    never reaches a recorded session by accident.
    """
    if role not in card["roles"]:
        raise ValueError(f"unknown role {role!r}; a card has roles A and B")
    if card["status"] != PRODUCTION and not allow_unchecked:
        raise UncheckedCardError(CHECKED_ONLY.format(card=card["id"], status=card["status"]))
    if (filled.card, filled.version) != (card["id"], card["version"]):
        raise ValueError(
            f"the fill is of {filled.card} version {filled.version}, "
            f"not {card['id']} version {card['version']}"
        )

    spec = card["roles"][role]
    language = spec["language"]

    def show(text: str) -> str:
        return PLACEHOLDER.sub(lambda match: filled.details[match.group(1)].text[language], text)

    return {
        "card": card["id"],
        "version": card["version"],
        "role": role,
        "status": card["status"],
        "language": language,
        "goal": show(spec["goal"]),
        "constraints": [show(line) for line in spec["constraints"]],
        "details": [
            {
                "key": key,
                "label": card["details"][key]["label"][language],
                "text": filled.details[key].text[language],
            }
            for key in spec["details"]
        ],
    }
