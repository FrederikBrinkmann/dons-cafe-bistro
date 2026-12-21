"""Geschäftslogik rund um Bestellungen: Validierung, Anlegen, Bestätigen, Ablehnen.

Wird sowohl von der HTTP-API (routes/api.py) als auch vom Matrix-Worker
(matrix_worker.py) verwendet — daher keine Flask-Request-Abhängigkeiten hier,
nur `current_app` für Config/Logging.
"""
import json
import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import current_app

from . import archive, einvoice, fmt
from . import email as email_service
from . import invoice as invoice_service
from . import matrix_chat
from . import menu
from .slots import SlotError, SlotRules, hhmm, to_minutes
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


def local_now() -> datetime:
    """Jetzt in Kiel, ohne Zeitzone (der Container läuft in UTC)."""
    return datetime.now(LOCAL_TZ).replace(tzinfo=None)


def slot_rules() -> SlotRules:
    return SlotRules.from_config(current_app.config)


def _business_name() -> str:
    return current_app.config.get("BUSINESS_INFO", {}).get("name", "Don's Café & Bistro")


def price_list() -> dict[str, float]:
    """Produkte und Preise des Bestellformulars. index.html ist die einzige Quelle, damit
    Website und Server nie verschiedene Preise haben."""
    return menu.price_list()


def _priced_items(items) -> list[dict]:
    """Mengen aus der Anfrage, Preise aus der eigenen Preisliste: Preise aus dem Browser
    sind manipulierbar und werden nie übernommen."""
    if not isinstance(items, list) or not items:
        raise ValidationError("Bitte wähle mindestens ein Produkt aus.")
    products, quantities = menu.catalog(), {}
    for raw in items:
        try:
            name, qty = str(raw["name"]), int(raw["qty"])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValidationError("Ungültige Produktangabe. Bitte lade die Seite neu.")
        if qty <= 0:
            continue
        if name not in products:
            raise ValidationError("Ein Produkt ist nicht mehr verfügbar. Bitte lade die Seite neu.")
        quantities[name] = quantities.get(name, 0) + qty
        if quantities[name] > MAX_QTY:
            raise ValidationError(f"Mehr als {MAX_QTY} Stück pro Produkt bitte telefonisch anfragen.")
    if not quantities:
        raise ValidationError("Bitte wähle mindestens ein Produkt aus.")
    # Die Art (Speisen/Getränke) wird mitgespeichert: Sie bestimmt den Steuersatz der
    # Rechnung, auch wenn das Formular später geändert wird.
    # Ebenso die Rechnungsbezeichnung („Bagel Cheddar“ statt „Cheddar“).
    items = []
    for name, qty in quantities.items():
        item = {"name": name, "qty": qty, "unit_price": products[name].price, "kind": products[name].kind}
        if products[name].invoice_name:
            item["invoice_name"] = products[name].invoice_name
        items.append(item)
    return items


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
    try:
        slot_rules().check(pickup_date, pickup_time, local_now())
    except SlotError as exc:
        raise ValidationError(str(exc))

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
    except (KeyError, TypeError, ValueError, OverflowError):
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
    note = ""
    if not in_decision_window(local_now()):
        start, end = decision_window()
        note = (f"🌙 Eingang außerhalb der Annahmezeit ({hhmm(start)}–{hhmm(end)} Uhr): Deine Reaktion wird "
                f"vorgemerkt und erst um {hhmm(start)} Uhr ausgeführt und dem Kunden gemailt.")
    try:
        sent = matrix_chat.send_order_to_chef(order, business_name, note=note)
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

CONFIRM, REJECT = "bestaetigen", "ablehnen"


# --- Annahmezeit -------------------------------------------------------------------
# Bestellen geht rund um die Uhr. Annahme und Absage gehen nur zwischen
# ORDER_DECISION_START und ORDER_DECISION_END an den Kunden (Ortszeit Kiel): Reagiert Don
# außerhalb, wird die Entscheidung vorgemerkt (Order.pending_action) und vom
# matrix_worker zu Beginn der nächsten Annahmezeit ausgeführt (run_due_decisions).

def decision_window() -> tuple[int, int]:
    cfg = current_app.config
    return to_minutes(cfg.get("ORDER_DECISION_START", "08:00")), to_minutes(cfg.get("ORDER_DECISION_END", "18:00"))


def in_decision_window(now: datetime) -> bool:
    start, end = decision_window()
    return start <= now.hour * 60 + now.minute < end


def next_decision_start(now: datetime) -> datetime:
    start, _ = decision_window()
    today = datetime(now.year, now.month, now.day) + timedelta(minutes=start)
    return today if now < today else today + timedelta(days=1)


async def decide(order: Order, action: str, matrix_client=None, now: datetime | None = None) -> str:
    """Dons Entscheidung per Reaktion: in der Annahmezeit sofort ausführen, sonst vormerken.
    Gibt "erledigt", "vorgemerkt" oder "ignoriert" zurück. Eine spätere andere Reaktion
    ersetzt eine vorgemerkte Entscheidung."""
    if order.status != "neu" or action not in (CONFIRM, REJECT):
        return "ignoriert"
    now = now or local_now()
    if in_decision_window(now):
        await (confirm_order if action == CONFIRM else reject_order)(order, matrix_client=matrix_client)
        return "erledigt"
    previous = order.pending_action
    order.pending_action = action
    db.session.commit()
    if previous != action:
        due = next_decision_start(now)
        what, other = ("Bestätigung", "❌ (Absage)") if action == CONFIRM else ("Absage", "✅ (Bestätigung)")
        day = "heute" if due.date() == now.date() else f"am {fmt.date_de(due.date())}"
        await _matrix_note(order, f"⏰ {what} für Bestellung #{order.id} vorgemerkt: wird {day} um "
                                  f"{due:%H:%M} Uhr ausgeführt und dem Kunden gemailt. Umentscheiden: mit "
                                  f"{other} reagieren.", matrix_client)
    return "vorgemerkt"


async def run_due_decisions(matrix_client=None, now: datetime | None = None) -> int:
    """Führt vorgemerkte Entscheidungen aus, sobald die Annahmezeit begonnen hat."""
    now = now or local_now()
    if not in_decision_window(now):
        return 0
    done = 0
    pending = Order.query.filter(Order.status == "neu", Order.pending_action.isnot(None)).order_by(Order.id).all()
    for order in pending:
        if order.pending_action == CONFIRM:
            await confirm_order(order, matrix_client=matrix_client)
        elif order.pending_action == REJECT:
            await reject_order(order, matrix_client=matrix_client)
        else:
            order.pending_action = None
            db.session.commit()
            continue
        done += 1
    return done


async def _matrix_note(order: Order, text: str, matrix_client=None) -> None:
    try:
        await matrix_chat.send_status_update(order, text, client=matrix_client)
    except Exception:
        log.exception("Matrix-Update für Bestellung #%s fehlgeschlagen.", order.id)


# --- Rechnung ausstellen, ablegen, verschicken ---------------------------------------

class InvoiceWithheld(Exception):
    """Die Rechnung darf so nicht raus (z. B. ohne Steuernummer); Text für Don."""


def _seller() -> einvoice.Seller:
    return einvoice.seller_settings(current_app.config, current_app.config.get("BUSINESS_INFO", {}))


def issue_invoice(order: Order) -> archive.Stored:
    """Stellt die Rechnung einmalig aus und legt sie ab (§ 14b UStG); danach liefert sie
    immer die abgelegte Fassung, auch wenn sich Steuersätze oder .env geändert haben.
    Wirft InvoiceWithheld ohne Steuernummer/USt-IdNr. (§ 14 Abs. 4 Nr. 2 UStG) und
    archive.ArchiveError, wenn die Ablage scheitert: dann wird nichts verschickt."""
    number = einvoice.invoice_number(order)
    stored = archive.load(number)
    if stored is not None:
        return stored
    data = invoice_service.order_data_or_none(order)
    seller = data.seller if data else _seller()
    if not seller.has_tax_id():
        raise InvoiceWithheld("Steuernummer fehlt (SELLER_TAX_NUMBER bzw. SELLER_VAT_ID in .env setzen)")
    pdf = invoice_service.generate_invoice_pdf(order, data)
    xml = invoice_service.generate_xrechnung(order, data)
    return archive.store(number, order.id, "rechnung", pdf, xml, einvoice.snapshot(data) if data else None)


def _stored_data(stored: archive.Stored | None) -> einvoice.InvoiceData | None:
    return einvoice.from_snapshot(stored.invoice) if stored is not None and stored.invoice else None


def _invoice_problem_notes(order: Order, exc: Exception) -> str:
    if isinstance(exc, InvoiceWithheld):
        return (f"\n⚠️ Rechnung nicht versendet: {exc}. Danach hier „rechnung {order.id}“ schreiben, "
                "dann geht sie an den Kunden.")
    return (f"\n⚠️ Rechnung konnte nicht erstellt oder abgelegt werden und wurde NICHT verschickt "
            f"({exc.__class__.__name__}, Details im Log). Nach der Behebung „rechnung {order.id}“ schreiben.")


def _glyph_note(order: Order) -> str:
    missing = invoice_service.order_unsupported_chars(order)
    if not missing:
        return ""
    return (f"\n⚠️ Die Rechnung kann diese Zeichen aus Name/Anschrift nicht darstellen und zeigt „?“: "
            f"{missing}. Bitte prüfen und ggf. eine korrigierte Rechnung schreiben.")


async def confirm_order(order: Order, matrix_client=None) -> bool:
    """Bestätigt eine Bestellung (idempotent). Gibt False zurück, wenn sie bereits
    bearbeitet war. Stellt die Rechnung aus, legt sie ab und schickt sie mit der
    Bestätigung an den Kunden (Kopie an INVOICE_COPY_EMAIL).

    ASYNC, weil der einzige Aufrufer der matrix_worker.py ist, der bereits in einem
    asyncio-Event-Loop läuft (Reaktion des Chefs auf die Bestellnachricht).

    matrix_client: der bereits eingeloggte Dauer-Sync-Client aus matrix_worker.py —
    MUSS für das Status-Update weitergereicht werden, siehe Hinweis in
    matrix_chat.send_status_update()."""
    if order.status != "neu":
        return False
    order.status = "bestaetigt"
    order.confirmed_at = datetime.utcnow()
    order.pending_action = None
    db.session.commit()

    business_name = _business_name()
    stored, notes = None, ""
    try:
        stored = issue_invoice(order)
        notes += _glyph_note(order)
    except Exception as exc:  # Bestätigung trotzdem verschicken, Rechnung später
        if not isinstance(exc, InvoiceWithheld):
            log.exception("Rechnung für Bestellung #%s nicht erstellt.", order.id)
        notes += _invoice_problem_notes(order, exc)

    mailed = False
    try:
        data = _stored_data(stored) if stored else invoice_service.order_data_or_none(order)
        mailed = email_service.send_customer_confirmation(
            order, business_name, stored.pdf if stored else None, stored.xml if stored else None, data=data,
            bcc=email_service.invoice_copy_recipients())
    except Exception:
        log.exception("Bestätigungsmail für Bestellung #%s fehlgeschlagen.", order.id)

    sent = f" Rechnung {stored.number} verschickt." if stored and mailed else ""
    await _matrix_note(
        order,
        f"✅ Bestellung #{order.id} bestätigt am {datetime.now(LOCAL_TZ).strftime('%d.%m.%Y %H:%M')}.{sent}"
        + ("" if mailed else MAIL_FAILED.format(order=order)) + notes,
        matrix_client,
    )
    return True


async def reject_order(order: Order, matrix_client=None) -> bool:
    """ASYNC — siehe Hinweis bei confirm_order()."""
    if order.status != "neu":
        return False
    order.status = "abgelehnt"
    order.pending_action = None
    db.session.commit()

    business_name = _business_name()
    mailed = False
    try:
        mailed = email_service.send_customer_rejection(order, business_name)
    except Exception:
        log.exception("Absage-Mail für Bestellung #%s fehlgeschlagen.", order.id)

    await _matrix_note(order, f"❌ Bestellung #{order.id} abgelehnt."
                       + ("" if mailed else MAIL_FAILED.format(order=order)), matrix_client)
    return True


async def send_invoice(order: Order, matrix_client=None) -> bool:
    """Befehl „rechnung <Nr.>“: Rechnung einer bestätigten Bestellung (erneut) schicken,
    z. B. nachdem die Steuernummer eingetragen wurde. Verschickt immer die abgelegte Fassung."""
    if order.status != "bestaetigt":
        await _matrix_note(order, f"ℹ️ Bestellung #{order.id} ist nicht bestätigt (Status: {order.status}), "
                                  "keine Rechnung verschickt.", matrix_client)
        return False
    try:
        stored = issue_invoice(order)
    except Exception as exc:
        if not isinstance(exc, InvoiceWithheld):
            log.exception("Rechnung für Bestellung #%s nicht erstellt.", order.id)
        await _matrix_note(order, _invoice_problem_notes(order, exc).strip(), matrix_client)
        return False
    mailed = False
    try:
        mailed = email_service.send_customer_invoice(order, _business_name(), stored.pdf, stored.xml,
                                                     data=_stored_data(stored),
                                                     bcc=email_service.invoice_copy_recipients())
    except Exception:
        log.exception("Rechnungsmail für Bestellung #%s fehlgeschlagen.", order.id)
    await _matrix_note(order, (f"🧾 Rechnung {stored.number} an {order.email} geschickt." if mailed
                               else MAIL_FAILED.format(order=order).strip()) + _glyph_note(order), matrix_client)
    return mailed


async def cancel_order(order: Order, matrix_client=None) -> bool:
    """Befehl „storno <Nr.>“: bestätigte Bestellung stornieren (AGB § 6). War schon eine
    Rechnung ausgestellt, entsteht aus der abgelegten Rechnung eine Stornorechnung
    (eigene Nummer ST-…, Verweis auf die Originalrechnung, § 14c UStG), die abgelegt und
    dem Kunden geschickt wird."""
    if order.status != "bestaetigt":
        await _matrix_note(order, f"ℹ️ Bestellung #{order.id} ist nicht bestätigt (Status: {order.status}), "
                                  "nichts storniert.", matrix_client)
        return False
    original = storno = None
    problem = ""
    try:
        original = archive.load(einvoice.invoice_number(order))
        if original is not None:
            number = einvoice.storno_number(order)
            storno = archive.load(number)
            if storno is None:
                if not original.invoice:
                    raise InvoiceWithheld(f"zu {original.number} gibt es keine Rechnungsdaten")
                data = einvoice.storno_data(einvoice.from_snapshot(original.invoice), number,
                                            local_now().date())
                pdf = invoice_service.generate_invoice_pdf(order, data)
                xml = invoice_service.generate_xrechnung(order, data) if original.xml else None
                storno = archive.store(number, order.id, "storno", pdf, xml, einvoice.snapshot(data))
    except Exception as exc:
        log.exception("Stornorechnung für Bestellung #%s nicht erstellt.", order.id)
        problem = f"Stornorechnung konnte nicht erstellt werden ({exc}). Bestellung bleibt bestätigt."
    if problem:
        await _matrix_note(order, f"⚠️ {problem}", matrix_client)
        return False

    order.status = "storniert"
    order.cancelled_at = datetime.utcnow()
    db.session.commit()
    mailed = False
    try:
        mailed = email_service.send_customer_cancellation(
            order, _business_name(), storno.pdf if storno else None, storno.xml if storno else None,
            original_number=original.number if original else "", bcc=email_service.invoice_copy_recipients())
    except Exception:
        log.exception("Storno-Mail für Bestellung #%s fehlgeschlagen.", order.id)
    what = (f"Stornorechnung {storno.number} zu {original.number} ausgestellt." if storno
            else "Es war noch keine Rechnung verschickt.")
    await _matrix_note(order, f"🚫 Bestellung #{order.id} storniert. {what}"
                       + ("" if mailed else MAIL_FAILED.format(order=order)), matrix_client)
    return True
