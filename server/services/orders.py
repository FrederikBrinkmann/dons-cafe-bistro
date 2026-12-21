"""Geschäftslogik rund um Bestellungen: Validierung, Anlegen, Bestätigen, Ablehnen.

Wird sowohl von der HTTP-API (routes/api.py) als auch vom Matrix-Worker
(matrix_worker.py) verwendet — daher keine Flask-Request-Abhängigkeiten hier,
nur `current_app` für Config/Logging.
"""
import json
import logging
import re
from datetime import datetime, timedelta

from flask import current_app

from . import email as email_service
from . import invoice as invoice_service
from . import matrix_chat
from ..extensions import db
from ..models import Order

log = logging.getLogger(__name__)


class ValidationError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _business_name() -> str:
    return current_app.config.get("BUSINESS_INFO", {}).get("name", "Don's Café & Bistro")


def validate_and_normalize(data: dict) -> dict:
    """Prüft den eingehenden JSON-Payload und gibt ihn normalisiert zurück.
    Wirft ValidationError mit einer für Endkunden verständlichen deutschen Meldung."""
    if not data.get("agb_accepted"):
        raise ValidationError("Bitte akzeptiere die AGB.")

    customer_name = (data.get("customer_name") or "").strip()
    email_addr = (data.get("email") or "").strip()
    if not customer_name:
        raise ValidationError("Bitte gib deinen Namen an.")
    if not email_addr or "@" not in email_addr:
        raise ValidationError("Bitte gib eine gültige E-Mail-Adresse an.")

    items = data.get("items") or []
    if not isinstance(items, list) or len(items) == 0:
        raise ValidationError("Bitte wähle mindestens ein Produkt aus.")

    cleaned_items = []
    for raw in items:
        try:
            qty = int(raw.get("qty", 0))
        except (TypeError, ValueError):
            qty = 0
        if qty <= 0:
            continue
        name = str(raw.get("name") or "Artikel")
        unit_price = raw.get("unit_price", None)
        if unit_price is not None:
            try:
                unit_price = float(unit_price)
            except (TypeError, ValueError):
                unit_price = None
        cleaned_items.append({"name": name, "qty": qty, "unit_price": unit_price})

    if not cleaned_items:
        raise ValidationError("Bitte wähle mindestens ein Produkt aus.")

    subtotal = sum((it["unit_price"] or 0) * it["qty"] for it in cleaned_items if it["unit_price"] is not None)
    min_order = current_app.config.get("MIN_ORDER_AMOUNT", 50)
    if subtotal > 0 and subtotal < min_order:
        raise ValidationError(f"Mindestbestellwert {min_order:.0f} € (Waren) nicht erreicht.")

    pickup_date = (data.get("pickup_date") or "").strip()
    pickup_time = (data.get("pickup_time") or "").strip()
    if not pickup_date:
        raise ValidationError("Bitte wähle ein Wunschdatum.")
    try:
        when = datetime.strptime(pickup_date + " " + (pickup_time or "00:00"), "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValidationError("Ungültiges Datum/Uhrzeit.")

    lead_hours = current_app.config.get("LEAD_TIME_HOURS", 48)
    if when < datetime.now() + timedelta(hours=lead_hours):
        raise ValidationError(f"Bitte mindestens {lead_hours} Stunden im Voraus bestellen.")

    billing = _billing_fields(data)

    method = data.get("method") or "Abholung"
    address = (data.get("address") or "").strip() if method == "Lieferung" else ""

    return {
        "customer_name": customer_name,
        "email": email_addr,
        "phone": (data.get("phone") or "").strip(),
        "method": method,
        "pickup_date": pickup_date,
        "pickup_time": pickup_time,
        "address": address,
        "message": (data.get("message") or "").strip(),
        "items": cleaned_items,
        "delivery_fee": float(data.get("delivery_fee") or 0),
        "total_estimate": float(data.get("total_estimate") or subtotal),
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

    return order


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
    try:
        pdf_bytes = invoice_service.generate_invoice_pdf(order)
        xml_bytes = invoice_service.generate_xrechnung(order)
        email_service.send_customer_confirmation(order, business_name, pdf_bytes, xml_bytes)
    except Exception:
        log.exception("Rechnungsversand für Bestellung #%s fehlgeschlagen.", order.id)

    try:
        await matrix_chat.send_status_update(
            order,
            f"✅ Bestellung #{order.id} bestätigt am {order.confirmed_at.strftime('%d.%m.%Y %H:%M')}.",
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
    try:
        email_service.send_customer_rejection(order, business_name)
    except Exception:
        log.exception("Absage-Mail für Bestellung #%s fehlgeschlagen.", order.id)

    try:
        await matrix_chat.send_status_update(
            order, f"❌ Bestellung #{order.id} abgelehnt.", client=matrix_client
        )
    except Exception:
        log.exception("Matrix-Update für Bestellung #%s fehlgeschlagen.", order.id)

    return True
