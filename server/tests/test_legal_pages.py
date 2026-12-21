"""Rechtstexte und Datenschutz: Seiten erreichbar, interne Links auflösbar,
keine automatisch geladenen Drittanbieter-Ressourcen (Google Fonts/Maps)."""
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

import pytest

from server.app import create_app
from server.config import Config


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"


PAGES = ["/", "/impressum", "/datenschutz", "/agb"]
LEGAL = ("impressum", "datenschutz", "agb")


@pytest.fixture
def client():
    return create_app(TestConfig).test_client()


class _Collector(HTMLParser):
    """Sammelt href/src-Attribute, auch aus data-de/data-en-HTML-Schnipseln."""

    def __init__(self):
        super().__init__()
        self.hrefs, self.srcs, self.iframes, self.stylesheets = [], [], [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("href"):
            self.hrefs.append(attrs["href"])
        if attrs.get("src"):
            self.srcs.append(attrs["src"])
        if tag == "iframe":
            self.iframes.append(attrs.get("src") or "")
        if tag == "link" and attrs.get("rel") == "stylesheet":
            self.stylesheets.append(attrs.get("href") or "")
        for key in ("data-de", "data-en"):
            if attrs.get(key) and "<" in attrs[key]:
                inner = _parse(attrs[key])
                self.hrefs += inner.hrefs
                self.srcs += inner.srcs
                self.iframes += inner.iframes
                self.stylesheets += inner.stylesheets


def _parse(html: str) -> _Collector:
    parser = _Collector()
    parser.feed(html)
    return parser


def _get_html(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    return response.get_data(as_text=True)


@pytest.mark.parametrize("path", PAGES)
def test_page_served(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert response.mimetype == "text/html"


def test_datenschutz_has_key_sections(client):
    html = _get_html(client, "/datenschutz")
    for heading in (
        "Datenschutzerklärung",
        "Verantwortlicher",
        "Hosting",
        "Server-Protokolle",
        "Bestellungen über das Bestellformular",
        "Matrix",
        "Resend",
        "donsLang",
        "Webanalyse mit Umami",
        "Deine Rechte",
        "Widerspruchsrecht nach Art. 21 DSGVO",
        "Unabhängiges Landeszentrum für Datenschutz Schleswig-Holstein",
        "Stand: 21. Dezember 2026",
    ):
        assert heading in html, heading


def test_impressum_uses_ddg_and_has_no_draft_note(client):
    html = _get_html(client, "/impressum")
    assert "§ 5 DDG" in html
    assert "TMG" not in html
    assert "Hinweis: Bitte die mit" not in html


@pytest.mark.parametrize("path", PAGES)
def test_no_third_party_fonts_or_maps(client, path):
    html = _get_html(client, path)
    assert "fonts.googleapis.com" not in html
    assert "fonts.gstatic.com" not in html
    parsed = _parse(html)
    assert parsed.iframes == [], f"{path} bettet iframes ein: {parsed.iframes}"
    for src in parsed.srcs + parsed.stylesheets:
        assert not urlsplit(src).netloc, f"{path} lädt externe Ressource {src}"


@pytest.mark.parametrize("path", PAGES)
def test_footer_links_all_legal_pages(client, path):
    hrefs = set(_parse(_get_html(client, path)).hrefs)
    for name in LEGAL:
        assert f"/{name}" in hrefs, f"{path} verlinkt /{name} nicht"


@pytest.mark.parametrize("path", PAGES)
def test_legal_links_resolve(client, path):
    hrefs = _parse(_get_html(client, path)).hrefs
    legal_links = [h for h in hrefs if any(name in h for name in LEGAL)]
    assert legal_links
    for href in legal_links:
        parts = urlsplit(href)
        assert not parts.netloc, href
        assert not parts.path.endswith(".html"), f"{path}: {href} sollte die saubere URL nutzen"
        assert client.get(parts.path).status_code == 200, href


@pytest.mark.parametrize("path", PAGES)
def test_local_assets_exist(client, path):
    parsed = _parse(_get_html(client, path))
    for ref in parsed.srcs + parsed.stylesheets:
        parts = urlsplit(ref)
        if parts.scheme or parts.netloc:
            continue
        target = parts.path if parts.path.startswith("/") else "/" + parts.path
        assert client.get(target).status_code == 200, ref


def test_font_css_references_existing_files(client):
    css = client.get("/assets/fonts/fonts.css")
    assert css.status_code == 200
    files = re.findall(r"url\('([^']+)'\)", css.get_data(as_text=True))
    assert files
    for name in files:
        assert client.get(f"/assets/fonts/{name}").status_code == 200, name


def test_language_preference_only_saved_on_click(client):
    html = _get_html(client, "/")
    match = re.search(r"function apply\(l\)\{(.*?)\n  \}", html, re.S)
    assert match, "apply() nicht gefunden"
    assert "localStorage.setItem" not in match.group(1)
    assert html.count("localStorage.setItem('donsLang'") == 1


def test_agb_has_no_draft_notes(client):
    html = _get_html(client, "/agb")
    assert 'class="todo"' not in html
    assert "Muster-Entwurf" not in html
    assert "Stand: 21. Dezember 2026" in html


def test_catering_drinks_use_19_percent_vat(client):
    """Getränke stehen in einer Kategorie mit data-kind="getraenke"; business.yaml gibt ihr 19 %.
    So bekommt auch ein neues Getränk im Formular automatisch 19 %."""
    import yaml
    from pathlib import Path

    html = _get_html(client, "/")
    form = html[html.index('data-panel="1"'):]
    start = form.index(">Kaltgetränke</h4>")
    category = form[form.rindex('<div class="prod-cat"', 0, start):start]
    assert 'data-kind="getraenke"' in category
    drinks = form[start:form.index("Süßes</h4>")]
    names = re.findall(r'class="prod" data-name="([^"]+)"', drinks)
    data = Path(__file__).resolve().parents[1] / "data" / "business.yaml"
    rates = yaml.safe_load(data.read_text(encoding="utf-8"))["invoice"]["vat_rates"]
    assert names
    assert rates["getraenke"] == "19" and rates["speisen"] == "7"
    for name in names:
        assert rates["items"].get(name, "19") == "19", name
