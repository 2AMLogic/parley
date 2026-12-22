"""Build the static preview: one page per card and role, holding only that role's half."""

from __future__ import annotations

import contextlib
import datetime as dt
import html
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scenarios.card import EXAMPLE, ROLES
from scenarios.details import fill
from scenarios.view import half

DEFAULT_OUT = Path("site/dist")
INDEX_FILE = "index.html"
MANIFEST = "preview-files.json"
# A card's id, a role and a suffix: the only shape of file a build ever removes.
CARD_FILE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*/[ab]\.(?:html|json)")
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


def _listed(out: Path) -> set[str]:
    """The card files the last build under ``out`` listed. Nothing else is ever removed."""
    try:
        files = json.loads((out / MANIFEST).read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError, TypeError):
        return set()
    if not isinstance(files, list):
        return set()
    return {name for name in files if isinstance(name, str) and CARD_FILE.fullmatch(name)}


def build(
    cards: Sequence[dict[str, Any]], out: Path, *, seed: int, today: dt.date | None = None
) -> list[Path]:
    """Write the preview of validated ``cards`` under ``out`` and return the files written.

    Each card is filled once from ``seed``, so a detail both roles may see reads the same on both
    pages. Each page is rendered from one role's half alone.

    The build lists its pages in ``preview-files.json``. A card file that the last build listed
    and this one does not write is removed, with its directory once that is empty, so a card that
    is gone leaves no page behind. Any other file under ``out`` stays. Every page is rendered
    before the first is written, so a card that cannot be shown leaves ``out`` as it was.
    """
    out = Path(out)
    today = today or dt.date.today()
    pages = {INDEX_FILE: _index(cards, seed, today)}
    for card in cards:
        filled = fill(card, seed=seed, today=today)
        for role in ROLES:
            view = half(card, filled, role, allow_unchecked=True)
            name = f"{card['id']}/{role.lower()}"
            pages[f"{name}.html"] = _page(view)
            pages[f"{name}.json"] = json.dumps(view, indent=2, ensure_ascii=False) + "\n"

    stale = _listed(out) - set(pages)
    for name, text in pages.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for name in sorted(stale):
        path = out / name
        if path.is_file():
            path.unlink()
        with contextlib.suppress(OSError):
            path.parent.rmdir()
    manifest = out / MANIFEST
    manifest.write_text(json.dumps({"files": sorted(pages)}, indent=2) + "\n", encoding="utf-8")
    return [*(out / name for name in pages), manifest]
