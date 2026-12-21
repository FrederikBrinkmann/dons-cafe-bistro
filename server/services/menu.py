"""Produkte des Bestellformulars in index.html: Name, Preis und Art (Speisen/Getränke).

index.html ist die einzige Quelle, damit Website, Preisprüfung und Rechnung nie
auseinanderlaufen. Die Art steht am Kategorie-Block des Formulars
(`<div class="prod-cat" data-kind="getraenke">`); daraus folgt der Steuersatz
(business.yaml, invoice.vat_rates). Ein neues Getränk in der Kategorie
„Kaltgetränke“ bekommt so automatisch 19 %, ohne dass jemand die YAML anpassen muss.

Rechnungsbezeichnung (§ 14 Abs. 4 Nr. 5 UStG: handelsübliche Bezeichnung): Im Formular
reicht „Cheddar“, weil die Überschrift „Bagels & Sandwiches“ daneben steht; auf der
Rechnung braucht es „Bagel Cheddar“. Dafür trägt der Kategorie-Block
`data-invoice-prefix="Bagel"`, ein einzelnes Produkt kann mit `data-invoice-name="…"`
eine eigene Bezeichnung bekommen. Der Bestellname bleibt für Kunde und Don unverändert.
"""
import re
from dataclasses import dataclass
from functools import lru_cache
from html import unescape
from pathlib import Path

from flask import current_app

KINDS = ("speisen", "getraenke")

_TOKEN = re.compile(r'<div class="(prod-cat|prod[^"]*)"([^>]*)>')
_ATTR = re.compile(r'([a-z][a-z-]*)="([^"]*)"')


@dataclass(frozen=True)
class Product:
    name: str
    price: float
    kind: str | None  # "speisen" | "getraenke" | None (ohne Kategorie)
    invoice_name: str = ""  # Bezeichnung auf der Rechnung, sonst name

    @property
    def billed_name(self) -> str:
        return self.invoice_name or self.name


def parse_catalog(text: str) -> dict[str, Product]:
    products, kind, prefix = {}, None, ""
    for match in _TOKEN.finditer(text):
        cls, attrs = match[1], {key: unescape(value) for key, value in _ATTR.findall(match[2])}
        if cls == "prod-cat":
            kind, prefix = attrs.get("data-kind") or None, " ".join(attrs.get("data-invoice-prefix", "").split())
            continue
        name, price = attrs.get("data-name"), attrs.get("data-price")
        if not name or not price or not re.fullmatch(r"[0-9]+(\.[0-9]+)?", price):
            continue
        billed = attrs.get("data-invoice-name") or (f"{prefix} {name}" if prefix else "")
        products[name] = Product(name, float(price), kind, " ".join(billed.split()))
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


def invoice_names() -> dict[str, str]:
    return {name: product.invoice_name for name, product in catalog().items() if product.invoice_name}
