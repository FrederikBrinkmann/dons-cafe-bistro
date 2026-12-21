"""Generiert die PDF-Rechnung für eine bestätigte Bestellung (reportlab, keine
Systemabhängigkeiten wie weasyprint/cairo) und für Geschäftskunden zusätzlich die
E-Rechnung (XRechnung). Beide verwenden dieselben Zahlen aus services/einvoice.py.

Gestaltung: A4 mit Rändern nach DIN 5008 (links 25 mm, Anschriftfeld ab 45 mm),
Logo und Schrift der Website (Mulish, SIL OFL, eingebettet als Teilmenge), Farben
der Website (Oliv #585c3b/#42452b, Creme #f5f3ea). Logo und Schriften liegen in
data/invoice/ (siehe README.md dort)."""
import io
import logging
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

from flask import current_app
from reportlab import rl_config
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import (BaseDocTemplate, Frame, KeepTogether, PageTemplate, Paragraph, Spacer, Table,
                                TableStyle)

from . import einvoice, menu

log = logging.getLogger(__name__)

ASSETS = Path(__file__).resolve().parent.parent / "data" / "invoice"
LOGO = ASSETS / "logo.png"
LOGO_RATIO = 198 / 783  # Höhe/Breite von logo.png

GREEN = colors.HexColor("#585c3b")
GREEN_DEEP = colors.HexColor("#42452b")
CREAM = colors.HexColor("#f5f3ea")
LINE = colors.HexColor("#e2ddcd")
INK = colors.HexColor("#26271d")
MUTED = colors.HexColor("#71725f")
WARN = colors.HexColor("#b3261e")

PAGE_W, PAGE_H = A4
LEFT, RIGHT = 25 * mm, 20 * mm
WIDTH = PAGE_W - LEFT - RIGHT  # 165 mm
FOOTER_TOP = 30 * mm           # Fußzeile (Kontakt-, Steuer-, Bankdaten) darunter
FIRST_TOP = 45 * mm            # Anschriftfeld nach DIN 5008, Form B
NEXT_TOP = 30 * mm             # Folgeseiten: schmale Kopfzeile
FOOTER_RULE = 24 * mm          # Linie über der Fußzeile, rechts daneben die Seitenzahl

FONT, FONT_BOLD, FONT_HEAVY = "Helvetica", "Helvetica-Bold", "Helvetica-Bold"

rl_config.useA85 = 0  # Bilder binär statt ASCII85 einbetten (PDF etwa ein Viertel kleiner)


def _register_fonts() -> None:
    """Mulish (Website-Schrift) einbetten; ohne die Dateien bleibt es bei Helvetica."""
    global FONT, FONT_BOLD, FONT_HEAVY
    if FONT == "Mulish":
        return
    try:
        for name, file in (("Mulish", "Mulish-Regular.ttf"), ("Mulish-Bold", "Mulish-Bold.ttf"),
                           ("Mulish-ExtraBold", "Mulish-ExtraBold.ttf")):
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, str(ASSETS / file)))
        pdfmetrics.registerFontFamily("Mulish", normal="Mulish", bold="Mulish-Bold",
                                      italic="Mulish", boldItalic="Mulish-Bold")
    except Exception:  # pragma: no cover - nur wenn die Schriftdateien fehlen
        log.exception("Schrift Mulish nicht verfügbar, Rechnung mit Helvetica.")
        return
    FONT, FONT_BOLD, FONT_HEAVY = "Mulish", "Mulish-Bold", "Mulish-ExtraBold"


def _business_info() -> dict:
    return current_app.config.get("BUSINESS_INFO", {})


def invoice_data(order) -> einvoice.InvoiceData:
    try:
        kinds = menu.kinds()
    except Exception:  # Formular nicht lesbar: dann zählen nur die gespeicherten Arten
        log.exception("Bestellformular nicht lesbar, Steuersätze ohne Produktart.")
        kinds = {}
    return einvoice.order_invoice_data(order, current_app.config, _business_info(), kinds)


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


# --- Formatierung ---------------------------------------------------------------

def _amount(value) -> str:
    """1234.5 -> "1.234,50" """
    text = f"{Decimal(str(value)):,.2f}"
    return text.replace(",", "X").replace(".", ",").replace("X", ".")


def _euro(value) -> str:
    return f"{_amount(value)}\u00a0€"


def _rate(rate) -> str:
    return f"{einvoice.percent(rate)}\u00a0%"


def _date(value: date) -> str:
    return value.strftime("%d.%m.%Y")


def _iban(iban: str) -> str:
    return " ".join(iban[i:i + 4] for i in range(0, len(iban), 4))


def _domain(business: dict) -> str:
    website = business.get("website") or current_app.config.get("SITE_DOMAIN") or ""
    return re.sub(r"^https?://", "", website).rstrip("/")


def _address_lines(address: str) -> list[str]:
    """"Holtenauer Str. 12, 24105 Kiel" -> ["Holtenauer Str. 12", "24105 Kiel"]"""
    match = re.match(r"^(.*?),\s*([0-9]{5}\s.*)$", address.strip())
    return [match.group(1), match.group(2)] if match else [address.strip()]


# --- Seitenrahmen -----------------------------------------------------------------

class _NumberedCanvas(canvas.Canvas):
    """Trägt „Seite x von y“ erst ein, wenn die Seitenzahl feststeht."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("initialFontName", FONT)
        kwargs.setdefault("lang", "de-DE")
        super().__init__(*args, **kwargs)
        self._page_states = []

    def showPage(self):
        self._page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._page_states)
        for state in self._page_states:
            self.__dict__.update(state)
            self.setFont(FONT, 7)
            self.setFillColor(MUTED)
            self.drawRightString(PAGE_W - RIGHT, FOOTER_RULE - 1.1 * mm, f"Seite {self._pageNumber} von {total}")
            super().showPage()
        super().save()


def _draw_lines(c, x, top, lines, size=7, leading=9.2, align="left"):
    y = top
    for text, bold in lines:
        c.setFont(FONT_BOLD if bold else FONT, size)
        if align == "right":
            c.drawRightString(x, y, text)
        else:
            c.drawString(x, y, text)
        y -= leading


def _page_decorations(seller: einvoice.Seller, business: dict, number: str, issue: str):
    brand = business.get("name", "Don's Café & Bistro")
    domain = _domain(business)

    def footer(c):
        c.setStrokeColor(LINE)
        c.setLineWidth(0.6)
        c.line(LEFT, FOOTER_RULE, PAGE_W - RIGHT - 20 * mm, FOOTER_RULE)
        c.setFillColor(MUTED)
        top = FOOTER_RULE - 4 * mm
        columns = [0, 38 * mm, 80 * mm, 120 * mm]
        company = [(seller.name, True)]
        if seller.owner:
            company.append((f"Inhaber: {seller.owner}", False))
        company += [(seller.street, False), (f"{seller.postcode} {seller.city}", False)]
        contact = [("Kontakt", True)]
        if seller.phone:
            contact.append((f"Tel. {seller.phone}", False))
        if seller.email:
            contact.append((seller.email, False))
        if domain:
            contact.append((domain, False))
        tax = [("Steuer", True)]
        if seller.tax_number:
            tax.append((f"Steuernummer {seller.tax_number}", False))
        if seller.vat_id:
            tax.append((f"USt-IdNr. {seller.vat_id}", False))
        bank = [("Bankverbindung", True)]
        if seller.iban:
            if seller.bank:
                bank.append((seller.bank, False))
            bank.append((f"IBAN {_iban(seller.iban)}", False))
            if seller.bic:
                bank.append((f"BIC {seller.bic}", False))
        for offset, lines in zip(columns, (company, contact, tax, bank)):
            if len(lines) > 1:
                _draw_lines(c, LEFT + offset, top, lines)
        if len(tax) == 1:  # Pflichtangabe fehlt: sichtbar machen statt still weglassen
            _draw_lines(c, LEFT + columns[2], top, tax)
            c.setFillColor(WARN)
            _draw_lines(c, LEFT + columns[2], top - 9.2, [("[Steuernummer fehlt:", False),
                                                          ("SELLER_TAX_NUMBER bzw.", False),
                                                          ("SELLER_VAT_ID setzen]", False)])

    def first_page(c, doc):
        c.saveState()
        width = 58 * mm
        height = width * LOGO_RATIO
        if LOGO.exists():
            c.drawImage(str(LOGO), LEFT, PAGE_H - 13 * mm - height, width=width, height=height, mask="auto")
        else:  # pragma: no cover
            c.setFont(FONT_HEAVY, 18)
            c.setFillColor(GREEN_DEEP)
            c.drawString(LEFT, PAGE_H - 25 * mm, brand)
        c.setFillColor(GREEN_DEEP)
        lines = [(brand, True), (f"{seller.street} · {seller.postcode} {seller.city}", False)]
        if seller.phone:
            lines.append((f"Tel. {seller.phone}", False))
        if domain:
            lines.append((domain, False))
        _draw_lines(c, PAGE_W - RIGHT, PAGE_H - 15.5 * mm, lines[:1], size=9, align="right")
        c.setFillColor(MUTED)
        _draw_lines(c, PAGE_W - RIGHT, PAGE_H - 20 * mm, lines[1:], size=7.5, leading=10, align="right")
        footer(c)
        c.restoreState()

    def later_pages(c, doc):
        c.saveState()
        width = 34 * mm
        if LOGO.exists():
            c.drawImage(str(LOGO), LEFT, PAGE_H - 12 * mm - width * LOGO_RATIO, width=width,
                        height=width * LOGO_RATIO, mask="auto")
        c.setFont(FONT_BOLD, 8.5)
        c.setFillColor(GREEN_DEEP)
        c.drawRightString(PAGE_W - RIGHT, PAGE_H - 16 * mm, f"Rechnung {number}")
        c.setFont(FONT, 7.5)
        c.setFillColor(MUTED)
        c.drawRightString(PAGE_W - RIGHT, PAGE_H - 20 * mm, f"vom {issue} · Fortsetzung")
        footer(c)
        c.restoreState()

    return first_page, later_pages


# --- Inhalt -------------------------------------------------------------------------

def _styles() -> dict:
    base = ParagraphStyle("base", fontName=FONT, fontSize=9.5, leading=13.5, textColor=INK)
    return {
        "base": base,
        "address": ParagraphStyle("address", parent=base, fontSize=10.5, leading=14),
        "sender": ParagraphStyle("sender", parent=base, fontSize=6.8, leading=8, textColor=MUTED),
        "label": ParagraphStyle("label", parent=base, fontSize=8, leading=11, textColor=MUTED),
        "value": ParagraphStyle("value", parent=base, fontSize=8.5, leading=11, fontName=FONT_BOLD),
        "title": ParagraphStyle("title", parent=base, fontName=FONT_HEAVY, fontSize=22, leading=26,
                                textColor=GREEN_DEEP),
        "cell": ParagraphStyle("cell", parent=base, fontSize=9, leading=11.5),
        "head": ParagraphStyle("head", parent=base, fontName=FONT_BOLD, fontSize=7.5, leading=9,
                               textColor=colors.white),
        "head_r": ParagraphStyle("head_r", parent=base, fontName=FONT_BOLD, fontSize=7.5, leading=9,
                                 textColor=colors.white, alignment=TA_RIGHT),
        "section": ParagraphStyle("section", parent=base, fontName=FONT_BOLD, fontSize=9.5, leading=13,
                                  textColor=GREEN_DEEP, spaceAfter=2),
        "small": ParagraphStyle("small", parent=base, fontSize=8, leading=11, textColor=MUTED),
    }


def _p(text, style) -> Paragraph:
    return Paragraph(escape(str(text)), style)


def _address_block(order, seller, buyer, st) -> list:
    sender = f"{seller.name} · {seller.street} · {seller.postcode} {seller.city}"
    block = [_p(sender, st["sender"]), Spacer(1, 3.5 * mm)]
    if buyer:
        lines = [buyer.name, f"z. Hd. {order.customer_name}", buyer.street, f"{buyer.postcode} {buyer.city}"]
    else:
        lines = [order.customer_name]
        if order.method == "Lieferung" and order.address:
            lines += _address_lines(order.address)
    block += [_p(line, st["address"]) for line in lines if line]
    return block


def _info_block(order, data, buyer, st) -> Table:
    issued = data.issue_date if data else einvoice.local_date(order.confirmed_at or order.created_at)
    service = _date(date.fromisoformat(order.pickup_date))
    if order.pickup_time:
        service += f", {order.pickup_time}\u00a0Uhr"
    rows = [
        ("Rechnungsnr.", einvoice.invoice_number(order)),
        ("Rechnungsdatum", _date(issued)),
        ("Bestellung", f"Nr. {order.id} vom {_date(einvoice.local_date(order.created_at))}"),
        ("Leistungsdatum", service),
        ("Leistung", order.method),
    ]
    if buyer and order.method == "Lieferung" and order.address:
        rows.append(("Lieferadresse", order.address))
    if buyer and order.buyer_reference:
        rows.append(("Ihre Referenz", order.buyer_reference))
    table = Table([[_p(label, st["label"]), _p(value, st["value"])] for label, value in rows],
                  colWidths=[25 * mm, 45 * mm])
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 1.3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.3),
    ]))
    return table


def _items_table(order, data, st) -> Table:
    gross = data is None or data.prices_include_vat
    suffix = "brutto" if gross else "netto"
    head = [_p("Pos.", st["head"]), _p("Menge", st["head_r"]), _p("Bezeichnung", st["head"]),
            _p("USt.", st["head_r"]), _p(f"Einzelpreis {suffix}", st["head_r"]),
            _p(f"Gesamt {suffix}", st["head_r"])]
    rows = [head]
    if data:
        for index, line in enumerate(data.lines, 1):
            shown = line.gross if gross else line.net
            unit = shown / line.quantity if gross else line.net_unit
            rows.append([str(index), str(line.quantity), _p(line.name, st["cell"]), _rate(line.rate),
                         _euro(unit), _euro(shown)])
    else:
        items = list(order.items())
        for index, item in enumerate(items, 1):
            known = item.get("unit_price") is not None
            rows.append([str(index), str(item["qty"]), _p(item["name"], st["cell"]), "",
                         _euro(item["unit_price"]) if known else "auf Anfrage",
                         _euro(item["unit_price"] * item["qty"]) if known else "auf Anfrage"])
        if order.delivery_fee:
            rows.append([str(len(items) + 1), "1", _p(einvoice.DELIVERY_NAME, st["cell"]), "",
                         _euro(order.delivery_fee), _euro(order.delivery_fee)])
    table = Table(rows, colWidths=[11 * mm, 15 * mm, 65 * mm, 16 * mm, 29 * mm, 29 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), GREEN),
        ("FONTNAME", (0, 1), (-1, -1), FONT),
        ("FONTSIZE", (0, 1), (-1, -1), 9),
        ("TEXTCOLOR", (0, 1), (-1, -1), INK),
        ("TEXTCOLOR", (0, 1), (0, -1), MUTED),
        ("ALIGN", (1, 1), (1, -1), "RIGHT"),
        ("ALIGN", (3, 1), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LINEBELOW", (0, 1), (-1, -1), 0.5, LINE),
        ("LINEBELOW", (0, -1), (-1, -1), 0.9, GREEN),
        ("TOPPADDING", (0, 0), (-1, -1), 3.4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.6),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _totals(order, data, st) -> list:
    widths = [27 * mm, 25 * mm, 23 * mm, 28 * mm]
    if data is None:
        total = Table([["Gesamt (vorläufig, Preise auf Anfrage folgen)", _euro(order.total_estimate)]],
                      colWidths=[80 * mm, 28 * mm], hAlign="RIGHT")
        total.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT_BOLD), ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
                                   ("FONTSIZE", (0, 0), (-1, -1), 9.5)]))
        return [total]
    rows = [["", "Netto", "USt.", "Brutto"]]
    for rate in sorted(data.bases):
        rows.append([f"USt. {_rate(rate)}", _euro(data.bases[rate]), _euro(data.taxes[rate]),
                     _euro(data.bases[rate] + data.taxes[rate])])
    several = len(data.bases) > 1
    if several:
        rows.append(["Summe", _euro(data.net_total), _euro(data.tax_total), _euro(data.gross_total)])
    breakdown = Table(rows, colWidths=widths)
    breakdown.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), FONT),
        ("FONTSIZE", (0, 0), (-1, 0), 7.5),
        ("TEXTCOLOR", (0, 0), (-1, 0), MUTED),
        ("FONTSIZE", (0, 1), (-1, -1), 9),
        ("TEXTCOLOR", (0, 1), (-1, -1), INK),
        ("TEXTCOLOR", (0, 1), (0, -1), MUTED),
        ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
        *([("LINEABOVE", (0, -1), (-1, -1), 0.5, LINE), ("FONTNAME", (0, -1), (-1, -1), FONT_BOLD)]
          if several else []),
        ("TOPPADDING", (0, 0), (-1, -1), 2.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    total = Table([["Rechnungsbetrag", _euro(data.gross_total)]], colWidths=[sum(widths) - 38 * mm, 38 * mm])
    total.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), GREEN_DEEP),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.white),
        ("FONTNAME", (0, 0), (-1, -1), FONT_HEAVY),
        ("FONTSIZE", (0, 0), (-1, -1), 11.5),
        ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    if data.prices_include_vat:
        note = ("Alle Preise inklusive der gesetzlichen Umsatzsteuer. Die enthaltene Umsatzsteuer ist "
                "nebenstehend je Steuersatz ausgewiesen.")
    else:
        note = "Alle Einzelpreise netto; die Umsatzsteuer ist rechts je Steuersatz ausgewiesen."
    layout = Table([[Paragraph(escape(note), st["small"]), [breakdown, Spacer(1, 2.5 * mm), total]]],
                   colWidths=[WIDTH - sum(widths), sum(widths)])
    layout.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                ("RIGHTPADDING", (0, 0), (0, 0), 12 * mm), ("RIGHTPADDING", (1, 0), (1, 0), 0),
                                ("TOPPADDING", (0, 0), (0, 0), 5.5)]))
    return [layout]


def _payment(order, data, seller, st) -> list:
    service = _date(date.fromisoformat(order.pickup_date))
    if data and data.bank_transfer:
        text = (f"Bitte überweisen Sie <b>{_euro(data.gross_total)}</b> ohne Abzug bis zum "
                f"<b>{_date(data.due_date)}</b> auf das nebenstehende Konto.<br/>"
                f"Verwendungszweck: <b>{escape(data.number)}</b>")
        rows = [("Kontoinhaber", seller.name), ("IBAN", _iban(seller.iban))]
        if seller.bic:
            rows.append(("BIC", seller.bic))
        if seller.bank:
            rows.append(("Bank", seller.bank))
        bank = Table([[_p(label, st["label"]), _p(value, st["value"])] for label, value in rows],
                     colWidths=[22 * mm, 52 * mm])
        bank.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                  ("TOPPADDING", (0, 0), (-1, -1), 0.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 0.6)]))
        left = [_p("Zahlung per Überweisung", st["section"]), Paragraph(text, st["base"])]
        cells, widths = [[left, bank]], [WIDTH - 78 * mm, 78 * mm]
    else:
        when = "bei der Lieferung" if order.method == "Lieferung" else "bei der Abholung"
        left = [_p("Zahlung", st["section"]),
                Paragraph(f"Bitte bezahlen Sie den Rechnungsbetrag {when} am {service}.", st["base"])]
        cells, widths = [[left]], [WIDTH]
    box = Table(cells, colWidths=widths)
    box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), CREAM),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (0, -1), 5 * mm),
        ("LEFTPADDING", (1, 0), (-1, -1), 4 * mm),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (-1, 0), (-1, -1), 5 * mm),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5 * mm),
        ("TOPPADDING", (1, 0), (-1, -1), 4.6 * mm),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.8 * mm),
    ]))
    return [box]


def generate_invoice_pdf(order) -> bytes:
    _register_fonts()
    business = _business_info()
    try:
        data = invoice_data(order)
    except einvoice.InvoiceDataError:
        data = None  # z. B. Preis auf Anfrage: einfache Übersicht ohne Steuerausweis
    seller = einvoice.seller_settings(current_app.config, business)
    buyer = einvoice.order_buyer(order)
    number = einvoice.invoice_number(order)
    issued = data.issue_date if data else einvoice.local_date(order.confirmed_at or order.created_at)
    st = _styles()

    buffer = io.BytesIO()
    doc = BaseDocTemplate(
        buffer, pagesize=A4, leftMargin=LEFT, rightMargin=RIGHT, topMargin=NEXT_TOP, bottomMargin=FOOTER_TOP,
        title=f"Rechnung {number}", author=seller.name, subject=f"Rechnung {number} zu Bestellung {order.id}",
        creator=business.get("name", "Don's Café & Bistro"),
    )
    first_page, later_pages = _page_decorations(seller, business, number, _date(issued))
    frame = dict(x1=LEFT, width=WIDTH, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([
        PageTemplate("first", [Frame(y1=FOOTER_TOP, height=PAGE_H - FIRST_TOP - FOOTER_TOP, id="first", **frame)],
                     onPage=first_page, autoNextPageTemplate="next"),
        PageTemplate("next", [Frame(y1=FOOTER_TOP, height=PAGE_H - NEXT_TOP - FOOTER_TOP, id="next", **frame)],
                     onPage=later_pages),
    ])

    head = Table([[_address_block(order, seller, buyer, st), _info_block(order, data, buyer, st)]],
                 colWidths=[95 * mm, 70 * mm])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0)]))
    story = [
        head,
        Spacer(1, 10 * mm),
        Paragraph(f"Rechnung <font size=13 color='#71725f'>&nbsp;{escape(number)}</font>", st["title"]),
        Spacer(1, 2.5 * mm),
        Paragraph("Vielen Dank für die Bestellung! Wir berechnen folgende Leistungen:", st["base"]),
        Spacer(1, 4 * mm),
        _items_table(order, data, st),
        Spacer(1, 3.5 * mm),
        *_totals(order, data, st),
        Spacer(1, 7 * mm),
    ]
    contact = " oder ".join(part for part in (f"Tel. {seller.phone}" if seller.phone else "", seller.email) if part)
    closing = "Es gelten unsere AGB: " + escape(_domain(business)) + "/agb."
    if contact:
        closing = f"Fragen zur Rechnung? {escape(contact)}. " + closing
    story.append(KeepTogether([*_payment(order, data, seller, st), Spacer(1, 4 * mm),
                               Paragraph(closing, st["small"])]))

    doc.build(story, canvasmaker=_NumberedCanvas)
    return buffer.getvalue()
