"""Geschäftslogik rund um Bestellungen: Validierung, Anlegen, Bestätigen, Ablehnen.

Wird sowohl von der HTTP-API (routes/api.py) als auch vom Matrix-Worker
(matrix_worker.py) verwendet — daher keine Flask-Request-Abhängigkeiten hier,
nur `current_app` für Config/Logging.
"""
import json
import logging
import re
from datetime import datetime, timedelta
from functools import lru_cache
from html import unescape
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import current_app

from . import email as email_service
from . import invoice as invoice_service
from . import matrix_chat
from ..extensions import db
from ..models import Order

log = logging.getLogger(__name__)

LOCAL_TZ = ZoneInfo("Europe/Berlin")
MAX_QTY = 500
EMAIL = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")


class ValidationError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _business_name() -> str:
    return current_app.config.get("BUSINESS_INFO", {}).get("name", "Don's Café & Bistro")


@lru_cache(maxsize=4)
def _parse_prices(path: str, mtime: float) -> dict[str, float]:
    text = Path(path).read_text(encoding="utf-8")
    found = re.findall(r'<div class="prod[^"]*" data-name="([^"]+)" data-price="([0-9.]+)"', text)
    return {unescape(name): float(price) for name, price in found}


def price_list() -> dict[str, float]:
    """Produkte und Preise des Bestellformulars. index.html ist die einzige Quelle, damit
    Website und Server nie verschiedene Preise haben."""
    path = Path(current_app.config["SITE_DIR"]) / "index.html"
    return _parse_prices(str(path), path.stat().st_mtime)


def _priced_items(items) -> list[dict]:
    """Mengen aus der Anfrage, Preise aus der eigenen Preisliste: Preise aus dem Browser
    sind manipulierbar und werden nie übernommen."""
    if not isinstance(items, list) or not items:
        raise ValidationError("Bitte wähle mindestens ein Produkt aus.")
    prices, quantities = price_list(), {}
    for raw in items:
        try:
            name, qty = str(raw["name"]), int(raw["qty"])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValidationError("Ungültige Produktangabe. Bitte lade die Seite neu.")
        if qty <= 0:
            continue
        if name not in prices:
            raise ValidationError("Ein Produkt ist nicht mehr verfügbar. Bitte lade die Seite neu.")
        quantities[name] = quantities.get(name, 0) + qty
        if quantities[name] > MAX_QTY:
            raise ValidationError(f"Mehr als {MAX_QTY} Stück pro Produkt bitte telefonisch anfragen.")
    if not quantities:
        raise ValidationError("Bitte wähle mindestens ein Produkt aus.")
    return [{"name": name, "qty": qty, "unit_price": prices[name]} for name, qty in quantities.items()]


def validate_and_normalize(data: dict) -> dict:
    """Prüft den eingehenden JSON-Payload und gibt ihn normalisiert zurück.
    Wirft ValidationError mit einer für Endkunden verständlichen deutschen Meldung."""
    if not data.get("agb_accepted"):
        raise ValidationError("Bitte akzeptiere die AGB.")

    customer_name = " ".join(str(data.get("customer_name") or "").split())[:120]
    email_addr = str(data.get("email") or "").strip()
    if not customer_name:
        raise ValidationError("Bitte gib deinen Namen an.")
    if len(email_addr) > 255 or not EMAIL.fullmatch(email_addr):
        raise ValidationError("Bitte gib eine gültige E-Mail-Adresse an.")

    cleaned_items = _priced_items(data.get("items"))
    subtotal = round(sum(it["unit_price"] * it["qty"] for it in cleaned_items), 2)
    min_order = current_app.config.get("MIN_ORDER_AMOUNT", 50)
    if subtotal < min_order:
        raise ValidationError(f"Mindestbestellwert {min_order:.0f} € (Waren) nicht erreicht.")

    pickup_date = str(data.get("pickup_date") or "").strip()
    pickup_time = str(data.get("pickup_time") or "").strip()
    if not pickup_date:
        raise ValidationError("Bitte wähle ein Wunschdatum.")
    try:
        # Ohne Uhrzeit zählt das Ende des Tages, sonst wäre der früheste wählbare Tag nie buchbar.
        when = datetime.strptime(pickup_date + " " + (pickup_time or "23:59"), "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValidationError("Ungültiges Datum/Uhrzeit.")

    lead_hours = current_app.config.get("LEAD_TIME_HOURS", 48)
    now = datetime.now(LOCAL_TZ).replace(tzinfo=None)  # der Container läuft in UTC
    if when < now + timedelta(hours=lead_hours):
        raise ValidationError(f"Bitte mindestens {lead_hours} Stunden im Voraus bestellen.")

    billing = _billing_fields(data)

    method = data.get("method") or "Abholung"
    if method not in ("Abholung", "Lieferung"):
        raise ValidationError("Bitte wähle Abholung oder Lieferung.")
    address = " ".join(str(data.get("address") or "").split())[:255] if method == "Lieferung" else ""
    if method == "Lieferung" and not address:
        raise ValidationError("Bitte gib eine Lieferadresse an.")
    delivery_fee = current_app.config.get("DELIVERY_FEE", 50.0) if method == "Lieferung" else 0.0
    total = round(subtotal + delivery_fee, 2)
    try:
        shown_total = float(data["total_estimate"])
    except (KeyError, TypeError, ValueError):
        raise ValidationError("Der Gesamtpreis fehlt. Bitte lade die Seite neu.")
    if not abs(shown_total - total) < 0.01:  # auch NaN ablehnen
        raise ValidationError("Die Preise haben sich geändert. Bitte lade die Seite neu.")

    return {
        "customer_name": customer_name,
        "email": email_addr,
        "phone": str(data.get("phone") or "").strip()[:50],
        "method": method,
        "pickup_date": pickup_date,
        "pickup_time": pickup_time,
        "address": address,
        "message": str(data.get("message") or "").strip()[:2000],
        "items": cleaned_items,
        "delivery_fee": delivery_fee,
        "total_estimate": total,
        "agb_accepted": True,
        "lang": data.get("lang") if data.get("lang") in ("de", "en") else "de",
        **billing,
    }


BILLING_LIMITS = {"company": 200, "billing_street": 200, "billing_postcode": 10,
                  "billing_city": 100, "buyer_reference": 100}


def _billing_fields(data: dict) -> dict:
    """Optionale Rechnungsanschrift für Geschäftskunden (E-Rechnung).

    Entweder alle Adressfelder samt Firma oder keines; eine halbe Anschrift
    würde eine unvollständige Rechnung ergeben."""
    values = {}
    for key, limit in BILLING_LIMITS.items():
        value = " ".join(str(data.get(key) or "").split())
        if len(value) > limit:
            raise ValidationError("Eine Angabe in der Rechnungsanschrift ist zu lang.")
        values[key] = value
    address = [values[key] for key in ("company", "billing_street", "billing_postcode", "billing_city")]
    if any(address) and not all(address):
        raise ValidationError("Bitte Firma, Straße, PLZ und Ort der Rechnungsanschrift vollständig angeben.")
    if values["billing_postcode"] and not re.fullmatch(r"[0-9]{5}", values["billing_postcode"]):
        raise ValidationError("Bitte eine fünfstellige PLZ für die Rechnungsanschrift angeben.")
    return values


def create_order(data: dict) -> Order:
    """Validiert, legt die Order an und benachrichtigt den Chef (Matrix, sonst E-Mail-Fallback).
    Wirft ValidationError bei ungültigen Eingaben. Benachrichtigungsfehler werden geloggt,
    nicht geworfen — eine einmal angelegte Order geht nie verloren."""
    clean = validate_and_normalize(data)

    order = Order(
        customer_name=clean["customer_name"],
        email=clean["email"],
        phone=clean["phone"],
        method=clean["method"],
        pickup_date=clean["pickup_date"],
        pickup_time=clean["pickup_time"],
        address=clean["address"],
        message=clean["message"],
        items_json=json.dumps(clean["items"], ensure_ascii=False),
        delivery_fee=clean["delivery_fee"],
        total_estimate=clean["total_estimate"],
        agb_accepted=clean["agb_accepted"],
        lang=clean["lang"],
        company=clean["company"] or None,
        billing_street=clean["billing_street"] or None,
        billing_postcode=clean["billing_postcode"] or None,
        billing_city=clean["billing_city"] or None,
        buyer_reference=clean["buyer_reference"] or None,
        status="neu",
    )
    db.session.add(order)
    db.session.commit()

    business_name = _business_name()
    sent = False
    try:
        sent = matrix_chat.send_order_to_chef(order, business_name)
        if sent:
            db.session.commit()
    except Exception:
        log.exception("Matrix-Versand für Bestellung #%s fehlgeschlagen.", order.id)
        sent = False

    if not sent:
        try:
            email_service.send_store_notification_fallback(order, business_name)
        except Exception:
            log.exception("E-Mail-Fallback für Bestellung #%s fehlgeschlagen.", order.id)

    try:
        email_service.send_customer_receipt(order, business_name)
    except Exception:
        log.exception("Eingangsbestätigung für Bestellung #%s fehlgeschlagen.", order.id)

    return order


MAIL_FAILED = ("\n⚠️ Die E-Mail an den Kunden konnte NICHT gesendet werden. "
               "Bitte selbst melden: {order.email} {order.phone}")


async def confirm_order(order: Order, matrix_client=None) -> bool:
    """Bestätigt eine Bestellung (idempotent). Gibt False zurück, wenn sie bereits
    bearbeitet war.

    ASYNC, weil der einzige Aufrufer der matrix_worker.py ist, der bereits in einem
    asyncio-Event-Loop läuft (Reaktion des Chefs auf die Bestellnachricht).

    matrix_client: der bereits eingeloggte Dauer-Sync-Client aus matrix_worker.py —
    MUSS für das Status-Update weitergereicht werden, siehe Hinweis in
    matrix_chat.send_status_update()."""
    if order.status != "neu":
        return False
    order.status = "bestaetigt"
    order.confirmed_at = datetime.utcnow()
    db.session.commit()

    business_name = _business_name()
    mailed = False
    try:
        pdf_bytes = invoice_service.generate_invoice_pdf(order)
        xml_bytes = invoice_service.generate_xrechnung(order)
        mailed = email_service.send_customer_confirmation(order, business_name, pdf_bytes, xml_bytes)
    except Exception:
        log.exception("Rechnungsversand für Bestellung #%s fehlgeschlagen.", order.id)

    try:
        await matrix_chat.send_status_update(
            order,
            f"✅ Bestellung #{order.id} bestätigt am {datetime.now(LOCAL_TZ).strftime('%d.%m.%Y %H:%M')}."
            + ("" if mailed else MAIL_FAILED.format(order=order)),
            client=matrix_client,
        )
    except Exception:
        log.exception("Matrix-Update für Bestellung #%s fehlgeschlagen.", order.id)

    return True


async def reject_order(order: Order, matrix_client=None) -> bool:
    """ASYNC — siehe Hinweis bei confirm_order()."""
    if order.status != "neu":
        return False
    order.status = "abgelehnt"
    db.session.commit()

    business_name = _business_name()
    mailed = False
    try:
        mailed = email_service.send_customer_rejection(order, business_name)
    except Exception:
        log.exception("Absage-Mail für Bestellung #%s fehlgeschlagen.", order.id)

    try:
        await matrix_chat.send_status_update(
            order, f"❌ Bestellung #{order.id} abgelehnt."
            + ("" if mailed else MAIL_FAILED.format(order=order)), client=matrix_client
        )
    except Exception:
        log.exception("Matrix-Update für Bestellung #%s fehlgeschlagen.", order.id)

    return True
