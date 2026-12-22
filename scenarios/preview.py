"""Build the static preview: one page per card and role, holding only that role's half."""

from __future__ import annotations

import datetime as dt
import html
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scenarios.card import EXAMPLE, ROLES
from scenarios.details import fill
from scenarios.view import half

DEFAULT_OUT = Path("site/dist")
LANGUAGE_NAMES = {"en": "English", "es": "Spanish"}
UI = {
    "en": {
        "title": "Cue card",
        "role": "You are role {role}",
        "meta": "Card {card}, version {version}, role {role}.",
        "language": "You speak English",
        "goal": "Your goal",
        "rules": "Rules",
        "details": "Details you can use",
        "example": "This is an example card: its text is a placeholder, and it is never used for "
        "a recorded session. ",
        "invented": "Every detail on this card was invented for this conversation. Never use a "
        "real name, number or address.",
    },
    "es": {
        "title": "Tarjeta de rol",
        "role": "Eres el rol {role}",
        "meta": "Tarjeta {card}, versión {version}, rol {role}.",
        "language": "Hablas en español",
        "goal": "Tu objetivo",
        "rules": "Normas",
        "details": "Datos que puedes usar",
        "example": "Esta es una tarjeta de ejemplo: el texto es un marcador de posición y nunca se "
        "usa en una sesión grabada. ",
        "invented": "Todos los datos de esta tarjeta se inventaron para esta conversación. No uses "
        "nunca un nombre, un número o una dirección reales.",
    },
}
STYLE = (
    "body{font-family:system-ui,sans-serif;max-width:40rem;margin:2rem auto;"
    "padding:0 1rem;line-height:1.5}"
    "code{font-size:0.9em}dt{font-weight:600;margin-top:0.75rem}dd{margin:0}.meta,.note{color:#444}"
    "table{border-collapse:collapse}td,th{padding:0.25rem 0.75rem 0.25rem 0;text-align:left}"
)
HEAD = """<!doctype html>
<html lang="{language}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{title}</title>
<style>{style}</style>
</head>
<body>
<main>
"""
PAGE = """{head}<h1>{title}</h1>
<p class="meta">{role_line}. {language_line}.
{meta}</p>
<h2>{goal_heading}</h2>
<p>{goal}</p>
<h2>{rules_heading}</h2>
<ul>
{rules}</ul>
<h2>{details_heading}</h2>
<dl>
{details}</dl>
<p class="note">{example}{invented}</p>
</main>
</body>
</html>
"""
INDEX = """{head}<h1>Scenario cue cards</h1>
<p>Each link opens one role's half of a card in <code>scenarios/cards/</code>, filled once with
invented details (fill seed {seed}; dates are counted from {today}). The other role's goal, rules
and private details are not in the page.</p>
<table>
<tr><th>Card</th><th>Setting</th><th>Status</th><th>Halves</th></tr>
{rows}</table>
<p>To see other invented details, build the preview again with another seed:
<code>python -m scenarios preview --seed N</code>.</p>
</main>
</body>
</html>
"""


def _page(view: dict[str, Any]) -> str:
    ui = UI[view["language"]]
    rules = "".join(f"<li>{html.escape(line)}</li>\n" for line in view["constraints"])
    details = "".join(
        f"<dt>{html.escape(detail['label'])}</dt><dd>{html.escape(detail['text'])}</dd>\n"
        for detail in view["details"]
    )
    head = HEAD.format(language=view["language"], title=ui["title"], style=STYLE)
    return PAGE.format(
        head=head,
        title=ui["title"],
        role_line=ui["role"].format(role=view["role"]),
        language_line=ui["language"],
        meta=ui["meta"].format(
            card=f"<code>{html.escape(view['card'])}</code>",
            version=view["version"],
            role=view["role"],
        ),
        role=view["role"],
        goal_heading=ui["goal"],
        goal=html.escape(view["goal"]),
        rules_heading=ui["rules"],
        rules=rules,
        details_heading=ui["details"],
        details=details,
        example=ui["example"] if view["status"] == EXAMPLE else "",
        invented=ui["invented"],
    )


def _row(card: dict[str, Any]) -> str:
    links = " · ".join(
        f'<a href="{card["id"]}/{role.lower()}.html">Role {role} '
        f"({LANGUAGE_NAMES[card['roles'][role]['language']]})</a>"
        for role in ROLES
    )
    return (
        f"<tr><td><code>{html.escape(card['id'])}</code></td><td>{html.escape(card['setting'])}</td>"
        f"<td>{html.escape(card['status'])}</td><td>{links}</td></tr>\n"
    )


def _index(cards: Sequence[dict[str, Any]], seed: int, today: dt.date) -> str:
    head = HEAD.format(language="en", title="Scenario cue cards", style=STYLE)
    return INDEX.format(
        head=head,
        seed=seed,
        today=today.isoformat(),
        rows="".join(_row(card) for card in cards),
    )


def build(
    cards: Sequence[dict[str, Any]], out: Path, *, seed: int, today: dt.date | None = None
) -> list[Path]:
    """Write the preview of validated ``cards`` under ``out`` and return the files written.

    Each card is filled once from ``seed``, so a detail both roles may see reads the same on both
    pages. Each page is rendered from one role's half alone. Files left by an earlier build stay.
    """
    out = Path(out)
    today = today or dt.date.today()
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for card in cards:
        filled = fill(card, seed=seed, today=today)
        directory = out / card["id"]
        directory.mkdir(exist_ok=True)
        for role in ROLES:
            view = half(card, filled, role, allow_unchecked=True)
            page = directory / f"{role.lower()}.html"
            data = directory / f"{role.lower()}.json"
            page.write_text(_page(view), encoding="utf-8")
            data.write_text(json.dumps(view, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            written += [page, data]
    index = out / "index.html"
    index.write_text(_index(cards, seed, today), encoding="utf-8")
    return [index, *written]
