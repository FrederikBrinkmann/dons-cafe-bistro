"""Generiert die PDF-Rechnung für eine bestätigte Bestellung (reportlab, keine
Systemabhängigkeiten wie weasyprint/cairo) und für Geschäftskunden zusätzlich die
E-Rechnung (XRechnung). Beide verwenden dieselben Zahlen aus services/einvoice.py."""
import io
import logging

from flask import current_app
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

from . import einvoice

log = logging.getLogger(__name__)


def _business_info() -> dict:
    return current_app.config.get("BUSINESS_INFO", {})


def invoice_data(order) -> einvoice.InvoiceData:
    return einvoice.order_invoice_data(order, current_app.config, _business_info())


def generate_xrechnung(order) -> bytes | None:
    """XRechnung für Geschäftskunden; None, wenn Angaben fehlen (wird geloggt)."""
    try:
        data = invoice_data(order)
        if data.buyer is None:
            return None
        return einvoice.xrechnung_xml(data)
    except einvoice.InvoiceDataError as exc:
        log.warning("Keine XRechnung für Bestellung #%s: %s", order.id, exc)
        return None


def _euro(value) -> str:
    return f"{value:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def _rate(rate) -> str:
    return f"{rate:g} %"


def generate_invoice_pdf(order) -> bytes:
    business = _business_info()
    domain = current_app.config.get("SITE_DOMAIN", "dons-cafe-bistro.de")
    try:
        data = invoice_data(order)
    except einvoice.InvoiceDataError:
        data = None  # z. B. Preis auf Anfrage: einfache Übersicht ohne Steuerausweis
    seller = einvoice.seller_settings(current_app.config, business)

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        topMargin=22 * mm,
        bottomMargin=22 * mm,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        title=f"Rechnung {einvoice.invoice_number(order)}",
    )
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontSize=18, spaceAfter=4)
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=9, textColor=colors.grey)
    normal = styles["Normal"]

    def para(text, style=normal):
        story.append(Paragraph(escape(str(text)), style))

    story = []
    story.append(Paragraph(escape(business.get("name", "Don's Café & Bistro")), h1))
    sender = [seller.name + (f", Inh. {seller.owner}" if seller.owner else "")]
    if seller.street:
        sender.append(f"{seller.street}, {seller.postcode} {seller.city}")
    else:
        sender.append(business.get("address", ""))
    if seller.phone:
        sender.append(f"Tel. {seller.phone}")
    if seller.email:
        sender.append(seller.email)
    for line in sender:
        para(line, small)
    story.append(Spacer(1, 12 * mm))

    buyer = einvoice.order_buyer(order)
    if buyer:
        for line in (buyer.name, f"z. Hd. {order.customer_name}", buyer.street, f"{buyer.postcode} {buyer.city}"):
            para(line)
    else:
        para(order.customer_name)
        if order.method == "Lieferung" and order.address:
            para(order.address)
    para(order.email, small)
    if order.phone:
        para(order.phone, small)
    story.append(Spacer(1, 8 * mm))

    invoice_no = einvoice.invoice_number(order)
    invoice_date = (order.confirmed_at or order.created_at).strftime("%d.%m.%Y")
    story.append(Paragraph(f"<b>Rechnung {escape(invoice_no)}</b>", styles["Heading2"]))
    para(f"Rechnungsdatum: {invoice_date}")
    day = ".".join(reversed(order.pickup_date.split("-")))
    when = day + (f", {order.pickup_time} Uhr" if order.pickup_time else "")
    para(f"Leistungsdatum ({order.method}): {when}")
    if order.method == "Lieferung" and order.address:
        para(f"Lieferadresse: {order.address}")
    if buyer and order.buyer_reference:
        para(f"Ihre Referenz: {order.buyer_reference}")
    story.append(Spacer(1, 6 * mm))

    price_label = "Einzelpreis (brutto)" if data and data.prices_include_vat else "Einzelpreis (netto)"
    sum_label = "Summe (brutto)" if data and data.prices_include_vat else "Summe (netto)"
    table_data = [["Menge", "Bezeichnung", "USt.", price_label, sum_label]]
    if data:
        for line in data.lines:
            shown = line.gross if data.prices_include_vat else line.net
            unit = (shown / line.quantity) if data.prices_include_vat else line.net_unit
            table_data.append([str(line.quantity), Paragraph(escape(line.name), normal), _rate(line.rate),
                               _euro(unit), _euro(shown)])
    else:
        for item in order.items():
            price = "auf Anfrage" if item.get("unit_price") is None else _euro(item["unit_price"])
            total = "auf Anfrage" if item.get("unit_price") is None else _euro(item["unit_price"] * item["qty"])
            table_data.append([str(item["qty"]), Paragraph(escape(item["name"]), normal), "", price, total])
        if order.delivery_fee:
            table_data.append(["1", "Lieferpauschale", "", _euro(order.delivery_fee), _euro(order.delivery_fee)])

    table = Table(table_data, colWidths=[16 * mm, 70 * mm, 16 * mm, 34 * mm, 34 * mm], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#585c3b")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2ddcd")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f3ea")]),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(table)
    story.append(Spacer(1, 6 * mm))

    if data:
        totals = [["Summe netto", _euro(data.net_total)]]
        for rate in sorted(data.bases):
            totals.append([f"zzgl. USt. {_rate(rate)} auf {_euro(data.bases[rate])}", _euro(data.taxes[rate])])
        totals.append(["Gesamtbetrag", _euro(data.gross_total)])
    else:
        totals = [["Gesamt (vorläufig, Preise auf Anfrage folgen)", _euro(order.total_estimate)]]
    totals_table = Table(totals, colWidths=[136 * mm, 34 * mm])
    totals_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 10),
                ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#585c3b")),
                ("TOPPADDING", (0, -1), (-1, -1), 6),
            ]
        )
    )
    story.append(totals_table)
    story.append(Spacer(1, 12 * mm))

    if data and data.bank_transfer:
        para(data.payment_terms, small)
        bank = f"IBAN {seller.iban}" + (f", BIC {seller.bic}" if seller.bic else "")
        para((seller.bank + ": " if seller.bank else "Bankverbindung: ") + bank, small)
    else:
        para("Zahlung erfolgt bei Abholung bzw. Lieferung.", small)
    if seller.vat_id:
        para(f"USt-IdNr.: {seller.vat_id}", small)
    if seller.tax_number:
        para(f"Steuernummer: {seller.tax_number}", small)
    if not (seller.vat_id or seller.tax_number):
        para("[USt-IdNr. bzw. Steuernummer fehlt — SELLER_VAT_ID/SELLER_TAX_NUMBER in .env setzen]", small)
    if data and data.prices_include_vat:
        para("Alle Einzelpreise inkl. gesetzlicher Umsatzsteuer.", small)
    para(f"Es gelten unsere AGB, siehe https://{domain}/agb", small)

    doc.build(story)
    return buffer.getvalue()
