"""Generiert eine PDF-Bestellbestätigung, keine Rechnung."""
import io
from html import escape

from flask import current_app
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def _business_info() -> dict:
    return current_app.config.get("BUSINESS_INFO", {})


def generate_confirmation_pdf(order) -> bytes:
    business = _business_info()
    domain = current_app.config.get("SITE_DOMAIN", "dons-cafe-bistro.de")

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        topMargin=22 * mm,
        bottomMargin=22 * mm,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        title=f"Bestellbestätigung {order.id:05d}",
    )
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontSize=18, spaceAfter=4)
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=9, textColor=colors.grey)
    normal = styles["Normal"]

    story = []
    story.append(Paragraph(escape(business.get("name", "Don's Café & Bistro")), h1))
    story.append(Paragraph(escape(business.get("address", "")), small))
    if business.get("phone"):
        story.append(Paragraph(f"Tel. {escape(business['phone'])}", small))
    story.append(Spacer(1, 14 * mm))

    confirmation_date = (order.confirmed_at or order.created_at).strftime("%d.%m.%Y")
    story.append(Paragraph(f"<b>Bestellbestätigung #{order.id:05d}</b>", styles["Heading2"]))
    story.append(Paragraph("Dies ist keine Rechnung.", normal))
    story.append(Paragraph(f"Bestätigt am: {confirmation_date}", normal))
    story.append(Spacer(1, 6 * mm))

    story.append(Paragraph("<b>Kunde</b>", normal))
    story.append(Paragraph(escape(order.customer_name), normal))
    story.append(Paragraph(escape(order.email), normal))
    if order.phone:
        story.append(Paragraph(escape(order.phone), normal))
    if order.method == "Lieferung" and order.address:
        story.append(Paragraph(f"Lieferadresse: {escape(order.address)}", normal))
    when = order.pickup_date + (f" {order.pickup_time} Uhr" if order.pickup_time else "")
    story.append(Paragraph(escape(f"{order.method}: {when}"), normal))
    story.append(Spacer(1, 8 * mm))

    table_data = [["Menge", "Bezeichnung", "Einzelpreis", "Summe"]]
    for item in order.items():
        if item.get("unit_price") is None:
            table_data.append([str(item["qty"]), item["name"], "auf Anfrage", "auf Anfrage"])
        else:
            unit = item["unit_price"]
            qty = item["qty"]
            table_data.append(
                [str(qty), item["name"], f"{unit:.2f} €", f"{unit * qty:.2f} €"]
            )

    subtotal = sum(
        (item["unit_price"] or 0) * item["qty"]
        for item in order.items()
        if item.get("unit_price") is not None
    )

    table = Table(table_data, colWidths=[20 * mm, 80 * mm, 35 * mm, 35 * mm])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#585c3b")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2ddcd")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f3ea")]),
                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(table)
    story.append(Spacer(1, 6 * mm))

    totals = [["Zwischensumme (geschätzt)", f"{subtotal:.2f} €"]]
    if order.delivery_fee:
        totals.append(["Lieferpauschale", f"{order.delivery_fee:.2f} €"])
    totals.append(["Gesamt (geschätzt)", f"{order.total_estimate:.2f} €"])
    totals_table = Table(totals, colWidths=[135 * mm, 35 * mm])
    totals_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 10.5),
                ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#585c3b")),
                ("TOPPADDING", (0, -1), (-1, -1), 6),
            ]
        )
    )
    story.append(totals_table)
    story.append(Spacer(1, 14 * mm))

    story.append(Paragraph("Zahlung erfolgt bei Abholung bzw. Lieferung.", small))
    story.append(Paragraph(f"Es gelten unsere AGB, siehe https://{escape(domain)}/agb", small))

    doc.build(story)
    return buffer.getvalue()
