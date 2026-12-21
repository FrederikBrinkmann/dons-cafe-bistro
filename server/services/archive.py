"""Ablage jeder ausgestellten Rechnung (§ 14b UStG: Doppel acht Jahre aufbewahren).

Beim Ausstellen werden die verschickten Dateien Byte für Byte abgelegt, dazu ein
JSON-Abbild der Rechnungsdaten (Positionen, Sätze, Beträge, Verkäufer- und Bankdaten):

    INVOICE_ARCHIVE_DIR/RE-00057.pdf
    INVOICE_ARCHIVE_DIR/RE-00057.xml    (nur mit XRechnung)
    INVOICE_ARCHIVE_DIR/RE-00057.json

Eine abgelegte Rechnung wird nie überschrieben. Erneutes Versenden und die
Stornorechnung verwenden diese Dateien, nicht eine Neuberechnung aus der Bestellung:
Steuersätze, Formular und .env können sich inzwischen geändert haben.

Standardordner ist server/instance/invoices (Docker-Volume orders_instance). Das ersetzt
keine Buchhaltung: Jede Rechnung geht zusätzlich als Kopie an INVOICE_COPY_EMAIL.
"""
import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from flask import current_app

NUMBER = re.compile(r"[A-Z]{2}-[0-9]{5,}")


class ArchiveError(RuntimeError):
    """Rechnung konnte nicht abgelegt werden; sie darf dann nicht verschickt werden."""


@dataclass
class Stored:
    number: str
    pdf: bytes
    xml: bytes | None
    meta: dict

    @property
    def invoice(self) -> dict | None:
        return self.meta.get("invoice")


def directory() -> Path:
    return Path(current_app.config["INVOICE_ARCHIVE_DIR"])


def _path(number: str, suffix: str) -> Path:
    if not NUMBER.fullmatch(number):
        raise ArchiveError(f"Ungültige Rechnungsnummer {number!r}")
    return directory() / f"{number}{suffix}"


def _write(path: Path, content: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "wb") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def load(number: str) -> Stored | None:
    """Die abgelegte Rechnung oder None. Vollständig ist sie erst mit der JSON-Datei,
    die als letzte geschrieben wird."""
    meta_path = _path(number, ".json")
    if not meta_path.exists():
        return None
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    pdf = _path(number, ".pdf").read_bytes()
    xml_path = _path(number, ".xml")
    xml = xml_path.read_bytes() if meta.get("xml_sha256") and xml_path.exists() else None
    if hashlib.sha256(pdf).hexdigest() != meta.get("pdf_sha256"):
        raise ArchiveError(f"Archivierte PDF {number} passt nicht zur Prüfsumme.")
    return Stored(number, pdf, xml, meta)


def store(number: str, order_id: int, kind: str, pdf: bytes, xml: bytes | None, invoice: dict | None) -> Stored:
    """Legt eine neue Rechnung ab. Wirft ArchiveError, wenn das nicht klappt oder die
    Nummer schon vergeben ist."""
    try:
        if load(number) is not None:
            raise ArchiveError(f"Rechnung {number} ist bereits archiviert.")
        directory().mkdir(parents=True, exist_ok=True)
        meta = {
            "number": number, "order_id": order_id, "kind": kind,
            "archived_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "pdf_sha256": hashlib.sha256(pdf).hexdigest(),
            "xml_sha256": hashlib.sha256(xml).hexdigest() if xml else None,
            "invoice": invoice,
        }
        _write(_path(number, ".pdf"), pdf)
        if xml:
            _write(_path(number, ".xml"), xml)
        _write(_path(number, ".json"), json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))
    except ArchiveError:
        raise
    except OSError as exc:
        raise ArchiveError(f"Rechnung {number} konnte nicht abgelegt werden: {exc}") from exc
    return Stored(number, pdf, xml, meta)
