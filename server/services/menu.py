"""Produkte des Bestellformulars in index.html: Name, Preis und Art (Speisen/Getränke).

index.html ist die einzige Quelle, damit Website, Preisprüfung und Rechnung nie
auseinanderlaufen. Die Art steht am Kategorie-Block des Formulars
(`<div class="prod-cat" data-kind="getraenke">`); daraus folgt der Steuersatz
(business.yaml, invoice.vat_rates). Ein neues Getränk in der Kategorie
„Kaltgetränke“ bekommt so automatisch 19 %, ohne dass jemand die YAML anpassen muss.
"""
import re
from dataclasses import dataclass
from functools import lru_cache
from html import unescape
from pathlib import Path

from flask import current_app

KINDS = ("speisen", "getraenke")

_TOKEN = re.compile(
    r'<div class="prod-cat"(?: data-kind="([^"]*)")?>'
    r'|<div class="prod[^"]*" data-name="([^"]+)" data-price="([0-9.]+)"'
)


@dataclass(frozen=True)
class Product:
    name: str
    price: float
    kind: str | None  # "speisen" | "getraenke" | None (ohne Kategorie)


def parse_catalog(text: str) -> dict[str, Product]:
    products, kind = {}, None
    for match in _TOKEN.finditer(text):
        category, name, price = match.groups()
        if name is None:
            kind = category or None
            continue
        name = unescape(name)
        products[name] = Product(name, float(price), kind)
    return products


@lru_cache(maxsize=4)
def _catalog(path: str, mtime: float) -> dict[str, Product]:
    return parse_catalog(Path(path).read_text(encoding="utf-8"))


def catalog() -> dict[str, Product]:
    path = Path(current_app.config["SITE_DIR"]) / "index.html"
    return _catalog(str(path), path.stat().st_mtime)


def price_list() -> dict[str, float]:
    return {name: product.price for name, product in catalog().items()}


def kinds() -> dict[str, str]:
    return {name: product.kind for name, product in catalog().items() if product.kind}
