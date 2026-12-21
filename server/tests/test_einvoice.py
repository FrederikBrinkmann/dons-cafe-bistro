"""Rechnungsbeträge, XRechnung (CII) und die optionale Rechnungsanschrift.

Die KoSIT-Prüfung läuft nur, wenn KOSIT_HOME auf einen Ordner mit validator.jar und
configuration/ (XRechnung-Konfiguration) zeigt, z. B. lokal vor einem Release.
"""
import json
import os
import sqlite3
import subprocess
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from server.app import create_app
from server.config import Config
from server.extensions import db
from server.models import Order
from server.services import einvoice, invoice

NS = {"rsm": einvoice.NS["rsm"], "ram": einvoice.NS["ram"]}


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SMTP_USER = ""
    SMTP_FROM = "rechnung@example.org"
    SELLER_VAT_ID = "DE123456789"
    SELLER_TAX_NUMBER = ""
    SELLER_IBAN = "DE89 3704 0044 0532 0130 00"
    SELLER_BIC = "COBADEFFXXX"
    SELLER_BANK = "Beispielbank"
    MATRIX_ROOM_ID = ""
    ORDER_RATE_LIMIT = 0


@pytest.fixture
def app():
    return create_app(TestConfig)


def seller(**overrides):
    values = dict(name="Dons Cafe Bistro", owner="Morad Bdeiwi", street="Dreieckspl. 10", postcode="24103",
                  city="Kiel", country="DE", email="rechnung@example.org", phone="0178 9303643",
                  vat_id="DE123456789", iban="DE89370400440532013000", bic="COBADEFFXXX")
    values.update(overrides)
    return einvoice.Seller(**values)


def original_24001(prices_include_vat=False, **seller_overrides):
    """Nachbau der Originalrechnung 24001-L mit Beispieldaten (Nettopreise, 7 %)."""
    lines, bases, taxes = einvoice.compute_lines([
        ("Bagels (verschiedene Variationen)", 63, 6.00, Decimal(7)),
        ("Zimtschnecken (verschiedene Variationen)", 30, 4.00, Decimal(7)),
    ], prices_include_vat)
    buyer = einvoice.Buyer("Beispiel GmbH", "Musterweg 5a", "24103", "Kiel", "DE",
                           "einkauf@example.org", reference="24001-L")
    return einvoice.InvoiceData("24001-L", date(2024, 11, 25), date(2024, 11, 21), seller(**seller_overrides),
                                buyer, lines, prices_include_vat, bases, taxes, bank_transfer=True)


def test_original_invoice_totals():
    data = original_24001()
    assert [line.net for line in data.lines] == [Decimal("378.00"), Decimal("120.00")]
    assert (data.net_total, data.tax_total, data.gross_total) == (
        Decimal("498.00"), Decimal("34.86"), Decimal("532.86"))
    assert data.due_date == date(2024, 12, 9)


def test_gross_prices_keep_the_ordered_total():
    lines, bases, taxes = einvoice.compute_lines([
        ("Cheddar", 7, 8.00, Decimal(7)), ("Lachs Avocado", 3, 8.50, Decimal(7)),
        ("Fritz Limo", 11, 3.50, Decimal(19)), ("Lieferpauschale", 1, 50, Decimal(7)),
    ], True)
    gross = {rate: bases[rate] + taxes[rate] for rate in bases}
    assert gross == {Decimal(7): Decimal("131.50"), Decimal(19): Decimal("38.50")}
    assert taxes == {Decimal(7): Decimal("8.60"), Decimal(19): Decimal("6.15")}
    for rate in bases:
        assert sum(line.net for line in lines if line.rate == rate) == bases[rate]


def test_xml_contains_original_data():
    root = ET.fromstring(einvoice.xrechnung_xml(original_24001()))
    text = lambda path: root.find(path, NS).text  # noqa: E731
    assert text("rsm:ExchangedDocument/ram:ID") == "24001-L"
    agreement = "rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTradeAgreement/"
    assert text(agreement + "ram:BuyerTradeParty/ram:Name") == "Beispiel GmbH"
    assert text(agreement + "ram:SellerTradeParty/ram:SpecifiedTaxRegistration/ram:ID") == "DE123456789"
    settlement = "rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTradeSettlement/"
    assert text(settlement + "ram:SpecifiedTradeSettlementPaymentMeans/ram:PayeePartyCreditorFinancialAccount"
                             "/ram:IBANID") == "DE89370400440532013000"
    assert text(settlement + "ram:SpecifiedTradeSettlementHeaderMonetarySummation/ram:GrandTotalAmount") == "532.86"


def test_tax_number_without_vat_id_sets_seller_identifier():
    root = ET.fromstring(einvoice.xrechnung_xml(original_24001(vat_id="", tax_number="19 123 45678")))
    party = root.find("rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTradeAgreement/ram:SellerTradeParty", NS)
    assert party.find("ram:ID", NS).text == "19 123 45678"
    assert party.find("ram:SpecifiedTaxRegistration/ram:ID", NS).get("schemeID") == "FC"


@pytest.mark.parametrize("overrides, message", [
    ({"vat_id": "", "tax_number": ""}, "USt-IdNr."),
    ({"vat_id": "DE57902612833"}, r"DE \+ 9 Ziffern"),
    ({"street": ""}, "Straße"),
    ({"phone": ""}, "Telefon"),
    ({"iban": "DE00213900080022486059"}, "IBAN"),
])
def test_missing_or_wrong_seller_data_blocks_xml(overrides, message):
    with pytest.raises(einvoice.InvoiceDataError, match=message):
        einvoice.xrechnung_xml(original_24001(**overrides))


KOSIT_HOME = os.environ.get("KOSIT_HOME")


@pytest.mark.skipif(not KOSIT_HOME, reason="KOSIT_HOME nicht gesetzt")
@pytest.mark.parametrize("variant", ["vat_id", "tax_number", "gross", "storno"])
def test_kosit_accepts(tmp_path, variant):
    if variant == "vat_id":
        data = original_24001()
    elif variant == "storno":
        data = einvoice.storno_data(original_24001(prices_include_vat=True), "ST-24001", date(2024, 12, 2))
    elif variant == "tax_number":
        data = original_24001(vat_id="", tax_number="19 123 45678")
    else:
        data = original_24001(prices_include_vat=True)
    source = tmp_path / "invoice.xml"
    source.write_bytes(einvoice.xrechnung_xml(data))
    home = Path(KOSIT_HOME)
    subprocess.run(["java", "-jar", str(home / "validator.jar"), "-s", str(home / "configuration/scenarios.xml"),
                    "-r", str(home / "configuration"), "-o", str(tmp_path), str(source)],
                   check=False, capture_output=True, timeout=120)
    report = (tmp_path / "invoice-report.xml").read_text(encoding="utf-8")
    assert 'valid="true"' in report and "<rep:accept" in report, report[-3000:]


# --- Bestellungen --------------------------------------------------------------

def order_payload(**extra):
    when = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
    payload = {
        "agb_accepted": True, "customer_name": "Erika Muster", "email": "einkauf@example.org",
        "method": "Abholung", "pickup_date": when, "pickup_time": "10:00",
        "items": [{"name": "Cheddar", "qty": 7, "unit_price": 8.0},
                  {"name": "Fritz-Kola", "qty": 11, "unit_price": 3.5}],
        "total_estimate": 94.5,
    }
    payload.update(extra)
    return payload


BILLING = {"company": "Beispiel GmbH", "billing_street": "Musterweg 5a", "billing_postcode": "24103",
           "billing_city": "Kiel", "buyer_reference": "PO-17"}


def test_business_order_gets_xrechnung(app):
    client = app.test_client()
    response = client.post("/api/orders", json=order_payload(**BILLING))
    assert response.status_code == 201, response.get_json()
    with app.app_context():
        order = db.session.get(Order, response.get_json()["order_id"])
        order.confirmed_at = datetime(2026, 12, 21, 9, 0)
        assert order.company == "Beispiel GmbH"
        xml = invoice.generate_xrechnung(order)
        assert xml is not None
        root = ET.fromstring(xml)
        summation = root.find(".//ram:SpecifiedTradeSettlementHeaderMonetarySummation", NS)
        assert summation.find("ram:GrandTotalAmount", NS).text == "94.50"
        assert root.find(".//ram:BuyerReference", NS).text == "PO-17"
        pdf = invoice.generate_invoice_pdf(order)
        assert pdf.startswith(b"%PDF")


def test_private_order_has_pdf_only(app):
    client = app.test_client()
    response = client.post("/api/orders", json=order_payload())
    assert response.status_code == 201
    with app.app_context():
        order = db.session.get(Order, response.get_json()["order_id"])
        assert invoice.generate_xrechnung(order) is None
        assert invoice.generate_invoice_pdf(order).startswith(b"%PDF")


def test_price_on_request_has_no_xrechnung(app):
    items = [{"name": "Cheddar", "qty": 8, "unit_price": 8.0}, {"name": "Kuchen", "qty": 2, "unit_price": None}]
    response = app.test_client().post("/api/orders", json=order_payload(**BILLING))
    with app.app_context():
        order = db.session.get(Order, response.get_json()["order_id"])
        order.items_json = json.dumps(items)
        assert invoice.generate_xrechnung(order) is None
        assert invoice.generate_invoice_pdf(order).startswith(b"%PDF")


@pytest.mark.parametrize("billing", [
    {"company": "Beispiel GmbH"},
    {**BILLING, "billing_postcode": "2411"},
])
def test_incomplete_billing_address_is_rejected(app, billing):
    response = app.test_client().post("/api/orders", json=order_payload(**billing))
    assert response.status_code == 400


def test_existing_database_gets_new_columns(tmp_path):
    path = tmp_path / "orders.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE orders (id INTEGER PRIMARY KEY, created_at DATETIME NOT NULL, customer_name VARCHAR(120) "
            "NOT NULL, email VARCHAR(255) NOT NULL, phone VARCHAR(50), method VARCHAR(20) NOT NULL, pickup_date "
            "VARCHAR(10) NOT NULL, pickup_time VARCHAR(5), address VARCHAR(255), message TEXT, items_json TEXT NOT "
            "NULL, delivery_fee FLOAT NOT NULL, total_estimate FLOAT NOT NULL, agb_accepted BOOLEAN NOT NULL, lang "
            "VARCHAR(2) NOT NULL, status VARCHAR(20) NOT NULL, matrix_room_id VARCHAR(128), matrix_event_id "
            "VARCHAR(255), confirmed_at DATETIME)")
        connection.execute(
            "INSERT INTO orders (created_at, customer_name, email, method, pickup_date, items_json, delivery_fee, "
            "total_estimate, agb_accepted, lang, status) VALUES ('2026-12-01 10:00:00', 'Alt', 'a@example.org', "
            "'Abholung', '2026-12-05', ?, 0, 80, 1, 'de', 'neu')", (json.dumps([{"name": "Cheddar", "qty": 10,
                                                                               "unit_price": 8.0}]),))

    class FileDb(TestConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{path}"

    app = create_app(FileDb)
    create_app(FileDb)  # zweiter Start: nichts mehr zu tun
    with app.app_context():
        order = db.session.get(Order, 1)
        assert order.customer_name == "Alt" and order.company is None
