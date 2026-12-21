"""Rechnung im Ablauf: Ablage (§ 14b UStG), Kopie an die Buchhaltung, keine Rechnung ohne
Steuernummer, Nachsenden aus der Ablage, Stornorechnung und Annahmezeit 8 bis 18 Uhr."""
import asyncio
import json
import logging
import xml.etree.ElementTree as ET
from datetime import date, datetime

import pytest

from server.app import create_app
from server.extensions import db
from server.models import Order
from server.services import archive, einvoice, invoice, orders
from server.tests.test_einvoice import BILLING, NS, TestConfig, order_payload, original_24001
from server.tests.test_invoice_pdf import pages


@pytest.fixture
def app():
    from server.routes import api
    api._recent.clear()
    return create_app(TestConfig)


@pytest.fixture
def outbox(monkeypatch):
    """Mails und Matrix-Hinweise statt Versand."""
    sent = {"mails": [], "notes": [], "chef": []}

    def fake_send(subject, recipients, body, attachments=None, bcc=None):
        sent["mails"].append({"subject": subject, "to": recipients, "body": body, "bcc": bcc or [],
                              "files": {name: content for name, content, _ in attachments or []}})
        return True

    async def note(order, text, client=None):
        sent["notes"].append(text)

    def chef(order, business_name, note=""):
        sent["chef"].append(note)
        return False

    monkeypatch.setattr(orders.email_service, "_send", fake_send)
    monkeypatch.setattr(orders.matrix_chat, "send_status_update", note)
    monkeypatch.setattr(orders.matrix_chat, "send_order_to_chef", chef)
    return sent


def new_order(app, **extra) -> int:
    response = app.test_client().post("/api/orders", json=order_payload(**extra))
    assert response.status_code == 201, response.get_json()
    return response.get_json()["order_id"]


def run(coro):
    return asyncio.run(coro)


def confirmed(app, outbox, **extra) -> int:
    order_id = new_order(app, **extra)
    outbox["mails"].clear()
    with app.app_context():
        assert run(orders.confirm_order(db.session.get(Order, order_id)))
    return order_id


# --- Ablage und Kopie ------------------------------------------------------------------

def test_confirmed_invoice_is_archived_and_copied(app, outbox, invoice_archive):
    app.config["INVOICE_COPY_EMAIL"] = "buchhaltung@example.org"
    order_id = confirmed(app, outbox, **BILLING)
    number = f"RE-{order_id:05d}"
    mail = outbox["mails"][0]
    assert mail["to"] == ["einkauf@example.org"] and mail["bcc"] == ["buchhaltung@example.org"]
    pdf, xml = mail["files"][f"Rechnung-{order_id:05d}.pdf"], mail["files"][f"Rechnung-{order_id:05d}-XRechnung.xml"]
    # Die verschickten Bytes liegen unverändert in der Ablage, dazu die eingefrorenen Daten.
    assert (invoice_archive / f"{number}.pdf").read_bytes() == pdf
    assert (invoice_archive / f"{number}.xml").read_bytes() == xml
    meta = json.loads((invoice_archive / f"{number}.json").read_text(encoding="utf-8"))
    assert meta["kind"] == "rechnung" and meta["invoice"]["seller"]["iban"] == "DE89370400440532013000"
    assert meta["invoice"]["taxes"] == {"7": "3.66", "19": "6.15"}
    assert f"Rechnung {number} verschickt" in outbox["notes"][0]


def test_copy_goes_to_store_address_by_default(app, outbox):
    app.config["STORE_NOTIFICATION_EMAIL"] = "don@example.org"
    confirmed(app, outbox)
    assert outbox["mails"][0]["bcc"] == ["don@example.org"]


def test_resend_uses_the_archived_invoice_not_new_settings(app, outbox):
    order_id = confirmed(app, outbox, **BILLING)
    first = outbox["mails"][0]["files"]
    # Später ändern sich Steuersatz der Lieferpauschale, Bank und Formular-Zuordnung ...
    app.config.update(SELLER_IBAN="DE02120300000000202051", SELLER_BANK="Andere Bank")
    app.config["BUSINESS_INFO"]["invoice"]["vat_rates"]["getraenke"] = "7"
    try:
        with app.app_context():
            assert run(orders.send_invoice(db.session.get(Order, order_id)))
    finally:
        app.config["BUSINESS_INFO"]["invoice"]["vat_rates"]["getraenke"] = "19"
    again = outbox["mails"][1]
    assert again["subject"].startswith(f"Rechnung RE-{order_id:05d}")
    assert again["files"] == {name: content for name, content in first.items()}  # Byte für Byte dieselbe
    assert "Bitte überweise 94,50 € bis zum" in again["body"]


def test_archived_invoice_is_never_overwritten(app, outbox):
    order_id = confirmed(app, outbox)
    with app.app_context():
        with pytest.raises(archive.ArchiveError, match="bereits archiviert"):
            archive.store(f"RE-{order_id:05d}", order_id, "rechnung", b"%PDF-neu", None, None)


def test_archive_failure_sends_no_invoice(app, outbox, tmp_path):
    blocker = tmp_path / "kein-ordner"
    blocker.write_text("x")
    app.config["INVOICE_ARCHIVE_DIR"] = str(blocker / "invoices")
    confirmed(app, outbox)
    mail = outbox["mails"][0]
    assert mail["files"] == {} and "separaten E-Mail" in mail["body"]
    assert "NICHT verschickt" in outbox["notes"][0]


def test_snapshot_round_trip():
    data = original_24001()
    assert einvoice.from_snapshot(json.loads(json.dumps(einvoice.snapshot(data)))) == data


# --- ohne Steuernummer keine Rechnung ---------------------------------------------------

def test_no_invoice_without_tax_number_until_it_is_set(app, outbox):
    app.config.update(SELLER_VAT_ID="", SELLER_TAX_NUMBER="")
    order_id = confirmed(app, outbox, **BILLING)
    mail = outbox["mails"][0]
    assert mail["files"] == {} and mail["bcc"] == []
    assert "Rechnung schicken wir dir in einer separaten E-Mail" in mail["body"]
    assert "Rechnung nicht versendet: Steuernummer fehlt" in outbox["notes"][0]
    assert f"„rechnung {order_id}“" in outbox["notes"][0]
    with app.app_context():
        assert db.session.get(Order, order_id).status == "bestaetigt"
        assert archive.load(f"RE-{order_id:05d}") is None
        app.config["SELLER_TAX_NUMBER"] = "19 123 45678"
        assert run(orders.send_invoice(db.session.get(Order, order_id)))
    text = " ".join(pages(outbox["mails"][1]["files"][f"Rechnung-{order_id:05d}.pdf"]))
    assert "Steuernummer 19 123 45678" in text and "fehlt" not in text


def test_startup_reports_missing_tax_number(caplog):
    class Live(TestConfig):
        TESTING = False
        SELLER_VAT_ID = ""
        SELLER_TAX_NUMBER = ""

    with caplog.at_level(logging.ERROR):
        create_app(Live)
    assert any("SELLER_TAX_NUMBER" in record.message for record in caplog.records)


# --- Zahlungshinweis wie in der PDF ------------------------------------------------------

def test_mail_payment_sentence_matches_pdf_even_without_xrechnung(app, outbox):
    app.config["SELLER_PHONE"] = " "  # XRechnung scheitert (Telefon fehlt), PDF fordert Überweisung
    order_id = confirmed(app, outbox, **BILLING)
    mail = outbox["mails"][0]
    assert f"Rechnung-{order_id:05d}-XRechnung.xml" not in mail["files"]
    pdf_text = " ".join(pages(mail["files"][f"Rechnung-{order_id:05d}.pdf"]))
    assert "Bitte überweisen Sie 94,50 €" in pdf_text
    assert "Bitte überweise 94,50 € bis zum" in mail["body"] and "Abholung." not in mail["body"]


# --- Storno ------------------------------------------------------------------------------

def test_cancellation_issues_storno_invoice(app, outbox, invoice_archive):
    order_id = confirmed(app, outbox, **BILLING)
    with app.app_context():
        order = db.session.get(Order, order_id)
        assert run(orders.cancel_order(order))
        assert order.status == "storniert" and order.cancelled_at is not None
        assert not run(orders.cancel_order(order))  # nur einmal
    number, original = f"ST-{order_id:05d}", f"RE-{order_id:05d}"
    mail = outbox["mails"][1]
    assert mail["subject"].startswith(f"Stornierung deiner Bestellung #{order_id}")
    assert f"Die Rechnung {original} ist damit aufgehoben" in mail["body"]
    pdf = mail["files"][f"Stornorechnung-{order_id:05d}.pdf"]
    assert (invoice_archive / f"{number}.pdf").read_bytes() == pdf
    text = " ".join(pages(pdf))
    for expected in (f"Stornorechnung {number}", f"Storno zu Rechnung {original} vom",
                     "1 7 Bagel Cheddar 7 % -8,00 € -56,00 €", "USt. 19 % -32,35 € -6,15 € -38,50 €",
                     "Stornobetrag -94,50 €", "Sie müssen nichts bezahlen"):
        assert expected in text, expected
    root = ET.fromstring(mail["files"][f"Stornorechnung-{order_id:05d}-XRechnung.xml"])
    assert root.find("rsm:ExchangedDocument/ram:TypeCode", NS).text == "381"
    settlement = "rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTradeSettlement/"
    assert root.find(settlement + "ram:InvoiceReferencedDocument/ram:IssuerAssignedID", NS).text == original
    assert root.find(settlement + "ram:SpecifiedTradeSettlementHeaderMonetarySummation/ram:GrandTotalAmount",
                     NS).text == "94.50"
    assert f"Stornorechnung {number} zu {original}" in outbox["notes"][-2]
    assert "nichts storniert" in outbox["notes"][-1]


def test_cancellation_without_issued_invoice(app, outbox):
    app.config.update(SELLER_VAT_ID="", SELLER_TAX_NUMBER="")
    order_id = confirmed(app, outbox)
    with app.app_context():
        assert run(orders.cancel_order(db.session.get(Order, order_id)))
    assert outbox["mails"][1]["files"] == {} and "noch keine Rechnung" in outbox["notes"][-1]


def test_storno_xml_without_iban_is_complete():
    data = einvoice.storno_data(original_24001(iban=""), "ST-24001", date(2024, 12, 1))
    root = ET.fromstring(einvoice.xrechnung_xml(data))
    assert root.find(".//ram:SpecifiedTradeSettlementPaymentMeans/ram:TypeCode", NS).text == "1"
    assert root.find(".//ram:InvoiceReferencedDocument/ram:IssuerAssignedID", NS).text == "24001-L"


# --- Annahmezeit -------------------------------------------------------------------------

NIGHT, MORNING = datetime(2026, 12, 21, 23, 15), datetime(2026, 12, 22, 8, 0)


def test_decision_at_night_waits_for_the_morning(app, outbox):
    order_id = new_order(app)
    outbox["mails"].clear()
    with app.app_context():
        order = db.session.get(Order, order_id)
        assert run(orders.decide(order, orders.REJECT, now=NIGHT)) == "vorgemerkt"
        assert run(orders.decide(order, orders.CONFIRM, now=NIGHT)) == "vorgemerkt"  # umentschieden
        assert order.status == "neu" and order.pending_action == orders.CONFIRM
        assert outbox["mails"] == []
        assert "am 22.12.2026 um 08:00 Uhr" in outbox["notes"][-1]
        assert run(orders.run_due_decisions(now=datetime(2026, 12, 22, 7, 59))) == 0
        assert run(orders.run_due_decisions(now=MORNING)) == 1
        assert order.status == "bestaetigt" and order.pending_action is None
        assert run(orders.run_due_decisions(now=MORNING)) == 0
    assert outbox["mails"][0]["subject"].startswith("Bestellbestätigung")


def test_decision_in_the_window_is_immediate(app, outbox):
    order_id = new_order(app)
    with app.app_context():
        order = db.session.get(Order, order_id)
        assert run(orders.decide(order, orders.REJECT, now=datetime(2026, 12, 22, 17, 59))) == "erledigt"
        assert order.status == "abgelehnt"
        assert run(orders.decide(order, orders.CONFIRM, now=MORNING)) == "ignoriert"


def test_window_edges(app):
    with app.app_context():
        assert not orders.in_decision_window(datetime(2026, 12, 22, 7, 59))
        assert orders.in_decision_window(datetime(2026, 12, 22, 8, 0))
        assert not orders.in_decision_window(datetime(2026, 12, 22, 18, 0))
        assert orders.next_decision_start(datetime(2026, 12, 22, 6, 0)) == MORNING
        assert orders.next_decision_start(NIGHT) == MORNING


def test_order_outside_window_tells_don(app, outbox, monkeypatch):
    monkeypatch.setattr(orders, "local_now", lambda: datetime(2026, 12, 21, 23, 10))
    new_order(app, pickup_date="2026-12-28")
    monkeypatch.setattr(orders, "local_now", lambda: datetime(2026, 12, 22, 9, 0))
    new_order(app, pickup_date="2026-12-28")
    assert "außerhalb der Annahmezeit (08:00–18:00 Uhr)" in outbox["chef"][0] and outbox["chef"][1] == ""


@pytest.mark.parametrize("start, end", [("18:00", "08:00"), ("08:00", "08:00"), ("8", "18:00")])
def test_bad_decision_window_is_refused(start, end):
    class Broken(TestConfig):
        ORDER_DECISION_START = start
        ORDER_DECISION_END = end

    with pytest.raises(ValueError):
        create_app(Broken)


# --- Rechnung: Kontoinhaber, Schriften, Fußzeile --------------------------------------------

def test_account_holder_for_payee_check(app):
    app.config["SELLER_ACCOUNT_HOLDER"] = "Morad Bdeiwi"
    with app.app_context():
        order = db.session.get(Order, new_order(app, **BILLING))
        text = " ".join(pages(invoice.generate_invoice_pdf(order)))
        root = ET.fromstring(invoice.generate_xrechnung(order))
    assert "Kontoinhaber Morad Bdeiwi" in text
    assert root.find(".//ram:PayeePartyCreditorFinancialAccount/ram:AccountName", NS).text == "Morad Bdeiwi"


def test_matrix_commands():
    from server.matrix_worker import COMMAND
    assert COMMAND.fullmatch("Storno #57").groups() == ("Storno", "57")
    assert COMMAND.fullmatch(" rechnung 12 ").groups() == ("rechnung", "12")
    assert COMMAND.fullmatch("storno bitte 57") is None and COMMAND.fullmatch("storno") is None
