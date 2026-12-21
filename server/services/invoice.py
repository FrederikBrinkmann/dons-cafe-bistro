"""Generiert die PDF-Rechnung für eine bestätigte Bestellung (reportlab, keine
Systemabhängigkeiten wie weasyprint/cairo) und für Geschäftskunden zusätzlich die
E-Rechnung (XRechnung). Beide verwenden dieselben Zahlen aus services/einvoice.py.

Gestaltung: A4 mit Rändern nach DIN 5008 (links 25 mm, Anschriftfeld ab 45 mm),
Logo und Schrift der Website (Mulish, SIL OFL, eingebettet als Teilmenge), Farben
der Website (Oliv #585c3b/#42452b, Creme #f5f3ea). Logo und Schriften liegen in
data/invoice/ (siehe README.md dort).

Kundenangaben in anderen Schriften (Kyrillisch, Griechisch, CJK) setzt die Rechnung mit
Ersatzschriften; was keine Schrift kann, erscheint als „?“ und wird gemeldet
(`unsupported_chars`), damit nie still ein Name fehlt.

Stornorechnungen entstehen aus den archivierten Daten der Originalrechnung
(services/archive.py, einvoice.storno_data) und zeigen die Beträge mit Minuszeichen."""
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
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import (BaseDocTemplate, Frame, KeepTogether, PageTemplate, Paragraph, Spacer, Table,
                                TableStyle)

from . import einvoice, fmt, menu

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
FALLBACK, FALLBACK_BOLD = "NotoSans", "NotoSans-Bold"
CJK, HANGUL = "STSong-Light", "HYSMyeongJo-Medium"
_GLYPHS: dict[str, set[int]] = {}  # Schrift -> enthaltene Zeichen (nur eingebettete TTFs)

rl_config.useA85 = 0  # Bilder binär statt ASCII85 einbetten (PDF etwa ein Viertel kleiner)


def _register_fonts() -> None:
    """Mulish (Website-Schrift) einbetten; ohne die Dateien bleibt es bei Helvetica.
    Dazu Noto Sans und die Asienschriften von reportlab als Ersatz für fehlende Zeichen."""
    global FONT, FONT_BOLD, FONT_HEAVY
    if FONT == "Mulish":
        return
    try:
        for name, file in (("Mulish", "Mulish-Regular.ttf"), ("Mulish-Bold", "Mulish-Bold.ttf"),
                           ("Mulish-ExtraBold", "Mulish-ExtraBold.ttf"), (FALLBACK, "NotoSans-Regular.ttf"),
                           (FALLBACK_BOLD, "NotoSans-Bold.ttf")):
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, str(ASSETS / file)))
            _GLYPHS[name] = set(pdfmetrics.getFont(name).face.charToGlyph)
        pdfmetrics.registerFontFamily("Mulish", normal="Mulish", bold="Mulish-Bold",
                                      italic="Mulish", boldItalic="Mulish-Bold")
        for name in (CJK, HANGUL):
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(UnicodeCIDFont(name))
    except Exception:  # pragma: no cover - nur wenn die Schriftdateien fehlen
        log.exception("Schrift Mulish nicht verfügbar, Rechnung mit Helvetica.")
        _GLYPHS.clear()
        return
    FONT, FONT_BOLD, FONT_HEAVY = "Mulish", "Mulish-Bold", "Mulish-ExtraBold"


def _is_hangul(code: int) -> bool:
    return 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF or 0x3130 <= code <= 0x318F


def _is_cjk(code: int) -> bool:
    return (0x3000 <= code <= 0x30FF or 0x3400 <= code <= 0x4DBF or 0x4E00 <= code <= 0x9FFF
            or 0xF900 <= code <= 0xFAFF or 0xFF00 <= code <= 0xFFEF)


def _font_for(char: str, bold: bool) -> str | None:
    """None: Hauptschrift; sonst die Ersatzschrift oder "?" (kein Zeichen vorhanden)."""
    code = ord(char)
    if not _GLYPHS or code in _GLYPHS[FONT] or char in "\n\t":
        return None
    if code in _GLYPHS[FALLBACK]:
        return FALLBACK_BOLD if bold else FALLBACK
    if _is_hangul(code):
        return HANGUL
    if _is_cjk(code):
        return CJK
    return "?"


def unsupported_chars(*texts) -> str:
    """Zeichen, die die Rechnung nicht darstellen kann (erscheinen dort als „?“)."""
    _register_fonts()
    found = []
    for text in texts:
        for char in str(text or ""):
            if _font_for(char, False) == "?" and char not in found:
                found.append(char)
    return "".join(found)


def order_unsupported_chars(order) -> str:
    return unsupported_chars(order.customer_name, order.address, getattr(order, "company", ""),
                             getattr(order, "billing_street", ""), getattr(order, "billing_city", ""),
                             getattr(order, "buyer_reference", ""))


def _markup(text, bold: bool = False) -> str:
    """Text für Paragraph: escaped, Abschnitte ohne Mulish-Zeichen in der Ersatzschrift."""
    out, run, current = [], [], None
    for char in str(text):
        font = _font_for(char, bold)
        if font == "?":
            font, char = None, "?"
        if font != current and run:
            chunk = escape("".join(run))
            out.append(f'<font name="{current}">{chunk}</font>' if current else chunk)
            run = []
        current = font
        run.append(char)
    if run:
        chunk = escape("".join(run))
        out.append(f'<font name="{current}">{chunk}</font>' if current else chunk)
    return "".join(out)


def _business_info() -> dict:
    return current_app.config.get("BUSINESS_INFO", {})


def invoice_data(order) -> einvoice.InvoiceData:
    try:
        kinds, names = menu.kinds(), menu.invoice_names()
    except Exception:  # Formular nicht lesbar: dann zählen nur die gespeicherten Angaben
        log.exception("Bestellformular nicht lesbar, Steuersätze ohne Produktart.")
        kinds, names = {}, {}
    return einvoice.order_invoice_data(order, current_app.config, _business_info(), kinds, names)


def order_data_or_none(order) -> einvoice.InvoiceData | None:
    """Rechnungsdaten; None bei Positionen ohne Preis (dann nur eine Übersicht)."""
    try:
        return invoice_data(order)
    except einvoice.InvoiceDataError:
        return None


_FROM_ORDER = object()


def generate_xrechnung(order, data=_FROM_ORDER) -> bytes | None:
    """XRechnung für Geschäftskunden; None, wenn Angaben fehlen (wird geloggt)."""
    try:
        if data is _FROM_ORDER:
            data = invoice_data(order)
        if data is None or data.buyer is None:
            return None
        return einvoice.xrechnung_xml(data)
    except einvoice.InvoiceDataError as exc:
        log.warning("Keine XRechnung für Bestellung #%s: %s", order.id, exc)
        return None


# --- Formatierung ---------------------------------------------------------------

def _amount(value) -> str:
    """1234.5 -> "1.234,50" """
    return fmt.amount(value)


def _euro(value) -> str:
    return fmt.euro(value, nbsp=True)


def _rate(rate) -> str:
    return f"{einvoice.percent(rate)}\u00a0%"


def _date(value: date) -> str:
    return fmt.date_de(value)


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


def _wrap(text: str, font: str, size: float, width: float) -> list[str]:
    """Zeilen, die in width passen: Umbruch an Leerzeichen, überlange Wörter hart."""
    lines, line = [], ""
    for word in text.split(" "):
        candidate = f"{line} {word}" if line else word
        if stringWidth(candidate, font, size) <= width:
            line = candidate
            continue
        if line:
            lines.append(line)
        while stringWidth(word, font, size) > width and len(word) > 1:
            cut = len(word)
            while cut > 1 and stringWidth(word[:cut], font, size) > width:
                cut -= 1
            lines.append(word[:cut])
            word = word[cut:]
        line = word
    lines.append(line)
    return lines


def _draw_lines(c, x, top, lines, size=7, leading=9.2, align="left", width=None):
    """Zeilen (text, fett[, höchstens n Zeilen]) untereinander; mit width umgebrochen,
    was über n Zeilen hinausgeht, wird mit … gekürzt."""
    rows = []
    for text, bold, *limit in lines:
        font = FONT_BOLD if bold else FONT
        parts = _wrap(text, font, size, width) if width else [text]
        if limit and len(parts) > limit[0]:
            parts = parts[:limit[0]]
            last = parts[-1]
            while last and stringWidth(last + "…", font, size) > width:
                last = last[:-1]
            parts[-1] = last.rstrip() + "…"
        rows += [(part, font) for part in parts]
    y = top
    for text, font in rows:
        c.setFont(font, size)
        if align == "right":
            c.drawRightString(x, y, text)
        else:
            c.drawString(x, y, text)
        y -= leading
    return len(rows)


FOOTER_COLUMNS = [(0, 36 * mm), (38 * mm, 40 * mm), (80 * mm, 38 * mm), (120 * mm, WIDTH - 120 * mm)]


def _page_decorations(seller: einvoice.Seller, business: dict, number: str, issue: str, title: str = "Rechnung"):
    brand = business.get("name", "Don's Café & Bistro")
    domain = _domain(business)

    def footer(c):
        c.setStrokeColor(LINE)
        c.setLineWidth(0.6)
        c.line(LEFT, FOOTER_RULE, PAGE_W - RIGHT - 20 * mm, FOOTER_RULE)
        c.setFillColor(MUTED)
        top = FOOTER_RULE - 4 * mm
        # höchstens fünf Zeilen je Spalte; lange Angaben werden umgebrochen bzw. gekürzt
        company = [(seller.name, True, 2)]
        if seller.owner:
            company.append((f"Inhaber: {seller.owner}", False, 1))
        company += [(seller.street, False, 1), (f"{seller.postcode} {seller.city}", False, 1)]
        contact = [("Kontakt", True)]
        if seller.phone:
            contact.append((f"Tel. {seller.phone}", False, 1))
        if seller.email:
            contact.append((seller.email, False, 2))
        if domain:
            contact.append((domain, False, 1))
        tax = [("Steuer", True)]
        if seller.tax_number:
            tax.append((f"Steuernummer {seller.tax_number}", False))
        if seller.vat_id:
            tax.append((f"USt-IdNr. {seller.vat_id}", False))
        bank = [("Bankverbindung", True)]
        if seller.iban:
            if seller.bank:
                bank.append((seller.bank, False, 2))
            bank.append((f"IBAN {_iban(seller.iban)}", False))
            if seller.bic:
                bank.append((f"BIC {seller.bic}", False))
        for (offset, width), lines in zip(FOOTER_COLUMNS, (company, contact, tax, bank)):
            if len(lines) > 1:
                _draw_lines(c, LEFT + offset, top, lines, width=width)
        if len(tax) == 1:  # Pflichtangabe fehlt: sichtbar machen (solche Rechnungen werden nicht verschickt)
            offset, width = FOOTER_COLUMNS[2]
            _draw_lines(c, LEFT + offset, top, tax)
            c.setFillColor(WARN)
            _draw_lines(c, LEFT + offset, top - 9.2, [("[Steuernummer fehlt: SELLER_TAX_NUMBER bzw. "
                                                       "SELLER_VAT_ID setzen]", False)], width=width)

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
        # Marke und Rechtsträger zusammen zeigen, damit „Dons Cafe Bistro“ in Absenderzeile,
        # Zahlungsbox und Fußzeile erkennbar dasselbe Unternehmen ist.
        legal = seller.name + (f" · Inh. {seller.owner}" if seller.owner else "")
        lines = [(brand, True)]
        if seller.name and legal != brand:
            lines.append((legal, False))
        lines.append((f"{seller.street} · {seller.postcode} {seller.city}", False))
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
        c.drawRightString(PAGE_W - RIGHT, PAGE_H - 16 * mm, f"{title} {number}")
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
    return Paragraph(_markup(text, bold=style.fontName in (FONT_BOLD, FONT_HEAVY)), style)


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
        ("Rechnungsnr.", data.number if data else einvoice.invoice_number(order)),
        ("Rechnungsdatum", _date(issued)),
    ]
    if data and data.is_storno:
        rows.append(("Storno zu", f"Rechnung {data.original_number}"
                     + (f" vom {_date(data.original_date)}" if data.original_date else "")))
    rows += [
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


def _sign(data) -> Decimal:
    """Stornorechnung: alle Beträge mit Minuszeichen."""
    return Decimal(-1) if data is not None and data.is_storno else Decimal(1)


def _items_table(order, data, st) -> Table:
    gross = data is None or data.prices_include_vat
    sign = _sign(data)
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
                         _euro(sign * unit), _euro(sign * shown)])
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
    sign = _sign(data)
    rows = [["", "Netto", "USt.", "Brutto"]]
    for rate in sorted(data.bases):
        rows.append([f"USt. {_rate(rate)}", _euro(sign * data.bases[rate]), _euro(sign * data.taxes[rate]),
                     _euro(sign * (data.bases[rate] + data.taxes[rate]))])
    several = len(data.bases) > 1
    if several:
        rows.append(["Summe", _euro(sign * data.net_total), _euro(sign * data.tax_total),
                     _euro(sign * data.gross_total)])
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
    total = Table([["Stornobetrag" if data.is_storno else "Rechnungsbetrag", _euro(sign * data.gross_total)]],
                  colWidths=[sum(widths) - 38 * mm, 38 * mm])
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
    if data and data.is_storno:
        left = [_p("Erstattung", st["section"]),
                Paragraph(f"Sie müssen nichts bezahlen. Falls Sie die Rechnung {escape(data.original_number)} "
                          "bereits bezahlt haben, erstatten wir Ihnen den Betrag.", st["base"])]
        cells, widths = [[left]], [WIDTH]
    elif data and data.bank_transfer:
        text = (f"Bitte überweisen Sie <b>{_euro(data.gross_total)}</b> ohne Abzug bis zum "
                f"<b>{_date(data.due_date)}</b> auf das nebenstehende Konto.<br/>"
                f"Verwendungszweck: <b>{escape(data.number)}</b>")
        rows = [("Kontoinhaber", seller.payee_name), ("IBAN", _iban(seller.iban))]
        if seller.bic:
            rows.append(("BIC", seller.bic))
        if seller.bank:
            rows.append(("Bank", seller.bank))
        bank = Table([[_p(label, st["label"]), _p(value, st["value"])] for label, value in rows],
                     colWidths=[22 * mm, 52 * mm])
        bank.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                  ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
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


def _intro(data) -> str:
    if data and data.is_storno:
        when = f" vom {_date(data.original_date)}" if data.original_date else ""
        return (f"Die Bestellung wurde storniert. Hiermit stornieren wir die Rechnung "
                f"{escape(data.original_number)}{when} vollständig:")
    return "Vielen Dank für die Bestellung! Wir berechnen folgende Leistungen:"


def generate_invoice_pdf(order, data=_FROM_ORDER) -> bytes:
    """PDF zur Bestellung. data: fertige Rechnungsdaten (z. B. Storno aus dem Archiv);
    ohne Angabe aus der Bestellung, None bei Positionen ohne Preis (nur Übersicht)."""
    _register_fonts()
    business = _business_info()
    if data is _FROM_ORDER:
        data = order_data_or_none(order)
    seller = data.seller if data else einvoice.seller_settings(current_app.config, business)
    buyer = data.buyer if data else einvoice.order_buyer(order)
    number = data.number if data else einvoice.invoice_number(order)
    issued = data.issue_date if data else einvoice.local_date(order.confirmed_at or order.created_at)
    title = "Stornorechnung" if data and data.is_storno else "Rechnung"
    st = _styles()

    buffer = io.BytesIO()
    doc = BaseDocTemplate(
        buffer, pagesize=A4, leftMargin=LEFT, rightMargin=RIGHT, topMargin=NEXT_TOP, bottomMargin=FOOTER_TOP,
        title=f"{title} {number}", author=seller.name, subject=f"{title} {number} zu Bestellung {order.id}",
        creator=business.get("name", "Don's Café & Bistro"),
    )
    first_page, later_pages = _page_decorations(seller, business, number, _date(issued), title)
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
        Paragraph(f"{title} <font size=13 color='#71725f'>&nbsp;{escape(number)}</font>", st["title"]),
        Spacer(1, 2.5 * mm),
        Paragraph(_intro(data), st["base"]),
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
