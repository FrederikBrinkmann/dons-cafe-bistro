"""Auffindbarkeit: Metadaten, strukturierte Daten, robots.txt und sitemap.xml."""
import json
import re
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from server.tests.test_legal_pages import client  # noqa: F401

DOMAIN = "https://donscafebistro.de/"
DAYS = {"Montag": "Monday", "Dienstag": "Tuesday", "Mittwoch": "Wednesday", "Donnerstag": "Thursday",
        "Freitag": "Friday", "Samstag": "Saturday", "Sonntag": "Sunday"}


def _home(client):
    return client.get("/").get_data(as_text=True)


def test_robots_and_sitemap(client):  # noqa: F811
    robots = client.get("/robots.txt")
    assert robots.status_code == 200 and robots.mimetype == "text/plain"
    text = robots.get_data(as_text=True)
    assert DOMAIN + "sitemap.xml" in text
    assert not re.search(r"^Disallow: /$", text, re.M)
    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert f"<loc>{DOMAIN}</loc>" in sitemap.get_data(as_text=True)


def test_home_metadata(client):  # noqa: F811
    html = _home(client)
    assert f'<link rel="canonical" href="{DOMAIN}">' in html
    assert "noindex" not in html
    assert len(re.findall(r"<h1[ >]", html)) == 1
    image = re.search(r'property="og:image" content="([^"]+)"', html).group(1)
    assert client.get(urlsplit(image).path).status_code == 200


def test_structured_data_matches_business_yaml(client):  # noqa: F811
    data = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', _home(client), re.S).group(1))
    info = yaml.safe_load((Path(__file__).resolve().parents[1] / "data" / "business.yaml").read_text(encoding="utf-8"))
    expected = {DAYS[day]: hours for day, hours in info["opening_hours"].items() if "-" in hours}
    actual = {day: f"{spec['opens']}-{spec['closes']}"
              for spec in data["openingHoursSpecification"] for day in spec["dayOfWeek"]}
    assert actual == expected
    for url in data["image"]:
        assert client.get(urlsplit(url).path).status_code == 200, url


def test_search_terms_in_title_and_headings(client):  # noqa: F811
    html = _home(client)
    title = re.search(r"<title>(.*?)</title>", html).group(1)
    h1 = re.search(r"<h1 .*?</h1>", html, re.S).group(0)
    headings = " ".join(re.findall(r"<h2 .*?</h2>", html, re.S))
    description = re.search(r'name="description" content="([^"]+)"', html).group(1)
    assert "Bagels" in title and "Kiel" in title and len(unescape(title)) <= 60
    assert "Bagels" in h1 and "Kiel" in h1
    assert "Bagel-Catering in Kiel" in headings
    assert len(unescape(description)) <= 160
