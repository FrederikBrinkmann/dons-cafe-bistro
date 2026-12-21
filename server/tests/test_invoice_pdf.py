"""PDF-Rechnung: Steuersatz je Position (Speisen/Getränke), Aufschlüsselung je Satz,
Pflichtangaben nach § 14 Abs. 4 UStG im Text der PDF, Logo, Schrift und Seitenumbruch."""
import io
import json
from datetime import datetime
from decimal import Decimal

import pytest
from pypdf import PdfReader

from server.app import create_app
from server.extensions import db
from server.models import Order
from server.services import einvoice, invoice, menu
from server.tests.test_einvoice import BILLING, TestConfig, order_payload

D = Decimal


@pytest.fixture
def app():
    return create_app(TestConfig)


def pages(pdf: bytes) -> list[str]:
    return [" ".join(page.extract_text().replace("\xa0", " ").split()) for page in PdfReader(io.BytesIO(pdf)).pages]


def posted_order(app, **extra) -> Order:
    response = app.test_client().post("/api/orders", json=order_payload(**extra))
    assert response.status_code == 201, response.get_json()
    order = db.session.get(Order, response.get_json()["order_id"])
    order.confirmed_at = datetime(2026, 12, 21, 9, 0)
    return order


def stored_order(items, **extra) -> Order:
    values = dict(customer_name="Lena Hansen", email="lena@example.org", method="Abholung",
                  pickup_date="2027-01-08", pickup_time="11:30", delivery_fee=0.0, agb_accepted=True,
                  status="bestaetigt", created_at=datetime(2026, 12, 18, 15, 0),
                  confirmed_at=datetime(2026, 12, 21, 9, 0))
    values.update(extra)
    total = sum(item["qty"] * item["unit_price"] for item in items) + values["delivery_fee"]
    order = Order(items_json=json.dumps(items, ensure_ascii=False), total_estimate=total, **values)
    db.session.add(order)
    db.session.commit()
    return order


# --- Steuersätze ----------------------------------------------------------------

def test_every_form_product_has_a_kind(app):
    with app.app_context():
        products = menu.catalog()
    html = (TestConfig.SITE_DIR / "index.html").read_text(encoding="utf-8")
    assert html.count('<div class="prod-cat"') == html.count('<div class="prod-cat" data-kind="')
    assert len(products) > 20
    assert all(product.kind in menu.KINDS for product in products.values())
    assert products["Fritz-Kola"].kind == "getraenke"
    assert products["Fritz-Limo Apfel-Kirsch-Holunder"].kind == "getraenke"
    assert products["Cheddar"].kind == "speisen" and products["Zimtschnecke Lotus"].kind == "speisen"


def test_form_kinds_give_food_7_and_drinks_19(app):
    vat_rates = app.config["BUSINESS_INFO"]["invoice"]["vat_rates"]
    with app.app_context():
        for product in menu.catalog().values():
            expected = D(19) if product.kind == "getraenke" else D(7)
            assert einvoice.rate_for(product.name, vat_rates, product.kind) == expected, product.name


def test_new_drink_in_drinks_category_gets_19_percent():
    html = ('<div class="prod-cat" data-kind="getraenke"><h4>Kaltgetränke</h4>'
            '<div class="prod" data-name="Mio Mio Mate" data-price="3.80"></div></div>'
            '<div class="prod-cat" data-kind="speisen">'
            '<div class="prod variant" data-name="Bagel &amp; Ei" data-price="6.50"></div></div>')
    products = menu.parse_catalog(html)
    assert products["Mio Mio Mate"] == menu.Product("Mio Mio Mate", 3.8, "getraenke")
    assert products["Bagel & Ei"].kind == "speisen"
    vat_rates = {"speisen": "7", "getraenke": "19", "default": "7", "items": {"Kakao": "7"}}
    assert einvoice.rate_for("Mio Mio Mate", vat_rates, "getraenke") == D(19)
    assert einvoice.rate_for("Kakao", vat_rates, "getraenke") == D(7)  # Ausnahme je Produkt geht vor
    assert einvoice.rate_for("Unbekannt", vat_rates, None) == D(7)


def test_order_stores_kind_and_old_orders_use_the_form(app):
    with app.app_context():
        order = posted_order(app)
        assert {item["name"]: item["kind"] for item in order.items()} == {
            "Cheddar": "speisen", "Fritz-Kola": "getraenke"}
        old = stored_order([{"name": "Cheddar", "qty": 7, "unit_price": 8.0},
                            {"name": "Fritz-Kola", "qty": 11, "unit_price": 3.5}])
        rates = {line.name: line.rate for line in invoice.invoice_data(old).lines}
        assert rates == {"Bagel Cheddar": D(7), "Fritz-Kola": D(19)}


def test_invoice_names_say_what_was_supplied(app):
    """§ 14 Abs. 4 Nr. 5 UStG: „Bagel Cheddar“ statt nur „Cheddar“; Bestellname bleibt."""
    with app.app_context():
        products = menu.catalog()
        assert products["Avocado (vegetarisch)"].billed_name == "Bagel Avocado (vegetarisch)"
        assert products["Eggdrop Sandwich"].billed_name == "Eggdrop Sandwich"
        assert products["Zimtschnecke Lotus"].billed_name == "Zimtschnecke Lotus"
        assert products["Fritz-Kola"].billed_name == "Fritz-Kola"
        order = posted_order(app, **BILLING)
        assert order.items()[0] == {"name": "Cheddar", "qty": 7, "unit_price": 8.0, "kind": "speisen",
                                    "invoice_name": "Bagel Cheddar"}
        assert "<ram:Name>Bagel Cheddar</ram:Name>" in invoice.generate_xrechnung(order).decode()
        assert "1 7 Bagel Cheddar 7 %" in " ".join(pages(invoice.generate_invoice_pdf(order)))


@pytest.mark.parametrize("setting, goods, expected", [
    ("anteilig", [(D("80"), D(7)), (D("20"), D(19))],
     [("Lieferpauschale (Anteil 7 %)", D("40.00"), D(7)), ("Lieferpauschale (Anteil 19 %)", D("10.00"), D(19))]),
    # 33,335 und 16,665 runden beide auf: der Cent zu viel geht von der größeren Position ab
    ("anteilig", [(D("66.67"), D(7)), (D("33.33"), D(19))],
     [("Lieferpauschale (Anteil 7 %)", D("33.33"), D(7)), ("Lieferpauschale (Anteil 19 %)", D("16.67"), D(19))]),
    ("anteilig", [(D("120"), D(7))], [("Lieferpauschale", D("50.00"), D(7))]),
    ("7", [(D("80"), D(7)), (D("20"), D(19))], [("Lieferpauschale", D("50.00"), D(7))]),
    ("19", [(D("80"), D(7))], [("Lieferpauschale", D("50.00"), D(19))]),
])
def test_delivery_fee_lines(setting, goods, expected):
    lines = einvoice.delivery_lines(50, goods, setting)
    assert [(name, amount, rate) for name, qty, amount, rate in lines] == expected
    assert sum(amount for _, _, amount, _ in lines) == D("50.00")


def test_pdf_and_xrechnung_show_the_same_rates_and_totals(app):
    with app.app_context():
        order = posted_order(app, method="Lieferung", address="Kaistraße 54, 24114 Kiel", total_estimate=144.5,
                             **BILLING)
        data = invoice.invoice_data(order)
        # 7 × 8,00 € Cheddar (7 %), 11 × 3,50 € Fritz-Kola (19 %), Lieferpauschale anteilig
        assert [(line.name, line.rate, line.gross) for line in data.lines] == [
            ("Bagel Cheddar", D(7), D("56.00")), ("Fritz-Kola", D(19), D("38.50")),
            ("Lieferpauschale (Anteil 7 %)", D(7), D("29.63")), ("Lieferpauschale (Anteil 19 %)", D(19), D("20.37"))]
        assert data.bases == {D(7): D("80.03"), D(19): D("49.47")}
        assert data.taxes == {D(7): D("5.60"), D(19): D("9.40")}
        assert data.gross_total == D("144.50")
        xml = invoice.generate_xrechnung(order).decode()
        for rate in data.bases:
            assert (f"<ram:CalculatedAmount>{data.taxes[rate]:.2f}</ram:CalculatedAmount>"
                    f"<ram:TypeCode>VAT</ram:TypeCode><ram:BasisAmount>{data.bases[rate]:.2f}</ram:BasisAmount>") in xml
        assert "<ram:GrandTotalAmount>144.50</ram:GrandTotalAmount>" in xml
        text = " ".join(pages(invoice.generate_invoice_pdf(order)))
    assert "USt. 7 % 80,03 € 5,60 € 85,63 €" in text
    assert "USt. 19 % 49,47 € 9,40 € 58,87 €" in text
    assert "Summe 129,50 € 15,00 € 144,50 €" in text
    assert "Rechnungsbetrag 144,50 €" in text


# --- Pflichtangaben und Gestaltung -------------------------------------------------

def test_business_invoice_has_all_mandatory_fields(app):
    """§ 14 Abs. 4 UStG: Namen und Anschriften, Steuernummer/USt-IdNr., Ausstellungsdatum,
    Rechnungsnummer, Menge und Bezeichnung, Leistungszeitpunkt, Entgelt je Steuersatz,
    Steuersatz und Steuerbetrag."""
    with app.app_context():
        order = posted_order(app, **BILLING)
        number = einvoice.invoice_number(order)
        text = " ".join(pages(invoice.generate_invoice_pdf(order)))
        when = datetime.strptime(order.pickup_date, "%Y-%m-%d").strftime("%d.%m.%Y")
    for expected in [
        "Dons Cafe Bistro", "Inhaber: Morad Bdeiwi", "Dreieckspl. 10", "24103 Kiel",        # Leistender
        "Beispiel GmbH", "z. Hd. Erika Muster", "Musterweg 5a", "24103 Kiel",               # Empfänger
        "USt-IdNr. DE123456789",                                                            # Nr. 2
        "Rechnungsdatum 21.12.2026",                                                        # Nr. 3
        f"Rechnungsnr. {number}", f"Rechnung {number}",                                     # Nr. 4
        "1 7 Bagel Cheddar 7 % 8,00 € 56,00 €", "2 11 Fritz-Kola 19 % 3,50 € 38,50 €",      # Nr. 5
        f"Leistungsdatum {when}, 10:00 Uhr", "Leistung Abholung",                           # Nr. 6
        "USt. 7 % 52,34 € 3,66 € 56,00 €", "USt. 19 % 32,35 € 6,15 € 38,50 €",              # Nr. 7 und 8
        "Rechnungsbetrag 94,50 €", "Ihre Referenz PO-17",
        "Bitte überweisen Sie 94,50 € ohne Abzug bis zum 04.01.2027",
        "Kontoinhaber Dons Cafe Bistro", "IBAN DE89 3704 0044 0532 0130 00", "BIC COBADEFFXXX",
        f"Verwendungszweck: {number}", "Dons Cafe Bistro · Inh. Morad Bdeiwi",
        "donscafebistro.de/agb", "Seite 1 von 1",
    ]:
        assert expected in text, expected


def test_private_pickup_invoice(app):
    with app.app_context():
        order = posted_order(app)
        text = " ".join(pages(invoice.generate_invoice_pdf(order)))
        when = datetime.strptime(order.pickup_date, "%Y-%m-%d").strftime("%d.%m.%Y")
    assert "Erika Muster" in text and "z. Hd." not in text
    assert f"Bitte bezahlen Sie den Rechnungsbetrag bei der Abholung am {when}." in text
    assert "Überweisung" not in text and "Ihre Referenz" not in text


def test_private_delivery_shows_address_lines(app):
    with app.app_context():
        order = posted_order(app, method="Lieferung", address="Holtenauer Straße 112, 24105 Kiel",
                             total_estimate=144.5)
        text = " ".join(pages(invoice.generate_invoice_pdf(order)))
    assert "Erika Muster Holtenauer Straße 112 24105 Kiel" in text
    assert "bei der Lieferung am" in text


def test_missing_tax_number_is_visible(app):
    app.config.update(SELLER_VAT_ID="", SELLER_TAX_NUMBER="")
    with app.app_context():
        text = " ".join(pages(invoice.generate_invoice_pdf(posted_order(app))))
    assert "Steuernummer fehlt" in text


def test_logo_and_font_are_embedded_and_file_stays_small(app):
    with app.app_context():
        pdf = invoice.generate_invoice_pdf(posted_order(app, **BILLING))
    page = PdfReader(io.BytesIO(pdf)).pages[0]
    images = [obj.get_object() for obj in page["/Resources"]["/XObject"].values()]
    assert any(image["/Subtype"] == "/Image" and image["/Width"] == 783 and "/SMask" in image for image in images)
    fonts = [font.get_object() for font in page["/Resources"]["/Font"].values()]
    embedded = [font["/BaseFont"] for font in fonts
                if "/FontDescriptor" in font and "/FontFile2" in font["/FontDescriptor"].get_object()]
    assert any("Mulish" in name for name in embedded)
    assert len(pdf) < 100_000


def test_long_order_continues_on_next_page(app):
    with app.app_context():
        products = menu.catalog().values()
        items = [{"name": p.name, "qty": 12, "unit_price": p.price, "kind": p.kind} for p in products]
        order = stored_order(items, method="Lieferung", address="Sophienblatt 20, 24114 Kiel", delivery_fee=50.0,
                             **BILLING)
        data = invoice.invoice_data(order)
        texts = pages(invoice.generate_invoice_pdf(order))
    assert len(texts) == 2
    assert "Seite 1 von 2" in texts[0] and "Seite 2 von 2" in texts[1]
    assert all("Pos. Menge Bezeichnung USt." in text for text in texts)  # Tabellenkopf wiederholt
    assert f"Rechnung {data.number}" in texts[1]
    total = invoice._euro(data.gross_total).replace("\xa0", " ")
    assert "Rechnungsbetrag" not in texts[0] and f"Rechnungsbetrag {total}" in texts[1]
    joined = " ".join(texts)
    for index, product in enumerate(products, 1):
        assert f"{index} 12 {product.billed_name} " in joined


def test_invoice_date_is_the_local_date():
    assert einvoice.local_date(datetime(2026, 12, 31, 23, 30)) == datetime(2027, 1, 1).date()
    assert einvoice.local_date(datetime(2026, 7, 1, 21, 59)) == datetime(2026, 7, 1).date()


def test_german_number_formats():
    assert invoice._euro(D("1234.5")) == "1.234,50\u00a0€"
    assert invoice._euro(0.5) == "0,50\u00a0€"
    assert invoice._euro(D("1234567.891")) == "1.234.567,89\u00a0€"
    assert invoice._rate(D("19.00")) == "19\u00a0%" and invoice._rate(7) == "7\u00a0%"
    assert einvoice.percent(D("7.5")) == "7.5"
    assert invoice._iban("DE89370400440532013000") == "DE89 3704 0044 0532 0130 00"
    assert invoice._address_lines("Holtenauer Str. 12, 24105 Kiel") == ["Holtenauer Str. 12", "24105 Kiel"]
    assert invoice._address_lines("Kiel, Bahnhof") == ["Kiel, Bahnhof"]


# --- Schriften und Fußzeile ---------------------------------------------------------

def test_names_in_other_scripts_are_printed(app):
    """Kyrillisch und Griechisch mit der Ersatzschrift; nichts verschwindet still."""
    with app.app_context():
        order = posted_order(app, customer_name="Иван Петренко", company="Ωμέγα Τρόφιμα GmbH",
                             billing_street="Łąkowa 5", billing_postcode="24103", billing_city="Kiel")
        text = " ".join(pages(invoice.generate_invoice_pdf(order)))
        assert invoice.order_unsupported_chars(order) == ""
    assert "Ωμέγα Τρόφιμα GmbH" in text and "z. Hd. Иван Петренко" in text and "Łąkowa 5" in text


def test_characters_without_font_are_marked_and_reported(app):
    with app.app_context():
        order = posted_order(app, customer_name="Łukasz 😀 王 محمد")
        text = " ".join(pages(invoice.generate_invoice_pdf(order)))
        missing = invoice.order_unsupported_chars(order)
    assert "😀" in missing and "م" in missing and "王" not in missing and "Ł" not in missing
    assert "Łukasz ?" in text


def _footer_spans(pdf: bytes):
    spans = []

    def visit(text, cm, tm, font, size):
        if text.strip() and font is not None:
            x, y = tm[4] * cm[0] + cm[4], tm[5] * cm[3] + cm[5]
            name = str(font["/BaseFont"]).split("+")[-1].replace("-Regular", "")
            spans.append((text, x, y, name, size * tm[0] * cm[0]))

    PdfReader(io.BytesIO(pdf)).pages[0].extract_text(visitor_text=visit)
    return [span for span in spans if span[2] < invoice.FOOTER_RULE]


def test_long_footer_values_stay_inside_their_columns(app):
    bank = "Förde Sparkasse Kiel-Eckernförde Hauptgeschäftsstelle Filiale Dreiecksplatz"
    app.config.update(SELLER_BANK=bank, SELLER_EMAIL="rechnungen-und-buchhaltung@donscafebistro.de")
    with app.app_context():
        pdf = invoice.generate_invoice_pdf(posted_order(app, **BILLING))
    spans = _footer_spans(pdf)
    assert spans
    right_edge = invoice.PAGE_W - invoice.RIGHT
    columns = [(invoice.LEFT + offset, invoice.LEFT + offset + width) for offset, width in invoice.FOOTER_COLUMNS]
    for text, x, y, font, size in spans:
        if text.startswith("Seite "):
            continue
        width = invoice.stringWidth(text.rstrip(), font, size)
        start, end = next((a, b) for a, b in columns if a - 0.5 <= x < b)
        assert x + width <= min(end, right_edge) + 0.5, (text, x + width, end)
    joined = " ".join(span[0] for span in spans)
    assert "Förde Sparkasse" in joined and "IBAN DE89 3704 0044 0532 0130 00" in joined
    assert "BIC COBADEFFXXX" in joined and "…" in joined  # Bankname gekürzt, IBAN/BIC vollständig
