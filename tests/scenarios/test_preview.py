"""The preview builds one page per card and role, and each page holds only that role's half."""

import datetime as dt
import html
import json

import pytest

from scenarios.card import load_cards
from scenarios.details import fill
from scenarios.preview import build
from scenarios.view import half
from tests.scenarios.support import EXAMPLE_IDS, card

TODAY = dt.date(2026, 12, 22)
ROLES = ("A", "B")
PRIVATE = {
    "front-desk-checkin": {"A": ["booking_ref", "phone"], "B": ["room_number", "rate"]},
    "lost-property": {
        "A": ["contact_phone", "home_address"],
        "B": ["report_number", "storage_room"],
    },
    "pharmacy-pickup": {"A": ["prescription_number"], "B": ["ready_time", "pharmacy_phone"]},
}
PAGES = [
    f"{card_id}/{role.lower()}.{suffix}"
    for card_id in EXAMPLE_IDS
    for role in ROLES
    for suffix in ("html", "json")
]


def build_preview(out, seed=7, cards=None):
    return build(load_cards() if cards is None else cards, out, seed=seed, today=TODAY)


def read(path):
    return path.read_text(encoding="utf-8")


def halves(card_id, seed=7):
    source = card(card_id)
    one = fill(source, seed=seed, today=TODAY)
    return one, {role: half(source, one, role, allow_unchecked=True) for role in ROLES}


class TestFiles:
    def test_it_writes_an_index_and_a_page_and_a_json_file_per_role(self, tmp_path):
        written = build_preview(tmp_path / "site")

        assert sorted(str(path.relative_to(tmp_path / "site")) for path in written) == sorted(
            ["index.html", *PAGES]
        )
        assert (tmp_path / "site" / "index.html").is_file()

    def test_the_index_links_to_each_half_and_names_the_setting(self, tmp_path):
        build_preview(tmp_path / "site")
        index = read(tmp_path / "site" / "index.html")

        for card_id in EXAMPLE_IDS:
            source = card(card_id)
            assert f'href="{card_id}/a.html"' in index
            assert f'href="{card_id}/b.html"' in index
            assert html.escape(source["setting"]) in index
            assert source["status"] in index
        assert "English" in index
        assert "Spanish" in index
        assert "seed 7" in index

    def test_each_json_file_is_the_roles_half(self, tmp_path):
        out = tmp_path / "site"
        build_preview(out)

        for card_id in EXAMPLE_IDS:
            _, views = halves(card_id)
            for role in ROLES:
                data = json.loads(read(out / card_id / f"{role.lower()}.json"))
                assert data == views[role]


class TestPages:
    @pytest.mark.parametrize("card_id", EXAMPLE_IDS)
    @pytest.mark.parametrize("role", ROLES)
    def test_each_page_shows_its_own_half(self, tmp_path, card_id, role):
        out = tmp_path / "site"
        build_preview(out)
        _, views = halves(card_id)
        view = views[role]
        page = read(out / card_id / f"{role.lower()}.html")

        assert f'<html lang="{view["language"]}">' in page
        assert html.escape(view["goal"]) in page
        for line in view["constraints"]:
            assert f"<li>{html.escape(line)}</li>" in page
        for detail in view["details"]:
            assert f"<dt>{html.escape(detail['label'])}</dt>" in page
            assert f"<dd>{html.escape(detail['text'])}</dd>" in page
        notice = (
            "This is an example card"
            if view["language"] == "en"
            else "Esta es una tarjeta de ejemplo"
        )
        assert notice in page

    def test_a_page_says_that_every_detail_is_invented(self, tmp_path):
        out = tmp_path / "site"
        build_preview(out)

        english = read(out / "pharmacy-pickup" / "a.html")
        spanish = read(out / "pharmacy-pickup" / "b.html")

        assert "Every detail on this card was invented" in english
        assert "Todos los datos de esta tarjeta se inventaron" in spanish

    @pytest.mark.parametrize("card_id", EXAMPLE_IDS)
    @pytest.mark.parametrize("role", ROLES)
    def test_a_page_never_holds_the_other_roles_half(self, tmp_path, card_id, role):
        out = tmp_path / "site"
        build_preview(out)
        _, views = halves(card_id)
        other = "B" if role == "A" else "A"
        theirs = views[other]
        private = PRIVATE[card_id][other]
        page = read(out / card_id / f"{role.lower()}.html")
        data = read(out / card_id / f"{role.lower()}.json")
        prose = [theirs["goal"], *theirs["constraints"]]
        prose += [detail["label"] for detail in theirs["details"] if detail["key"] in private]

        for text in prose:
            assert html.escape(text) not in page, text
            assert json.dumps(text, ensure_ascii=False) not in data, text

    def test_pages_load_nothing_from_the_network_and_run_no_script(self, tmp_path):
        out = tmp_path / "site"
        build_preview(out)

        for path in out.rglob("*.html"):
            page = read(path)
            assert "http://" not in page
            assert "https://" not in page
            assert "<script" not in page

    def test_card_text_is_escaped(self, tmp_path):
        out = tmp_path / "site"
        source = card("pharmacy-pickup")
        source["roles"]["A"]["goal"] = "Ask for <script>alert(1)</script> & leave."
        build_preview(out, cards=[source])

        page = read(out / "pharmacy-pickup" / "a.html")
        assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; leave." in page
        assert "<script>" not in page

    def test_another_seed_builds_another_preview(self, tmp_path):
        build_preview(tmp_path / "one", seed=1)
        build_preview(tmp_path / "two", seed=2)

        for relative in PAGES:
            if relative.endswith(".html"):
                assert read(tmp_path / "one" / relative) != read(tmp_path / "two" / relative)
