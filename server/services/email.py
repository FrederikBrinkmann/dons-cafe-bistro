"""E-Mail-Versand per smtplib (bewusst ohne Flask-Mail), damit auch der
eigenständige matrix_worker.py-Prozess ohne Flask-Request-Context Mails
verschicken kann."""
import logging
import smtplib
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid, parseaddr

from flask import current_app

from . import fmt

log = logging.getLogger(__name__)


def _send(subject: str, recipients: list[str], body: str,
          attachments: list[tuple[str, bytes, str]] | None = None, bcc: list[str] | None = None) -> bool:
    """True, wenn der Mailserver die Nachricht angenommen hat. bcc: zusätzliche Empfänger,
    die nicht im Kopf erscheinen (Rechnungskopie für die Buchhaltung)."""
    cfg = current_app.config
    if not cfg.get("SMTP_USER"):
        log.warning("SMTP_USER nicht gesetzt — E-Mail-Versand übersprungen: %s an %s", subject, recipients)
        return False
    if not recipients or not any(recipients):
        log.warning("Kein Empfänger für E-Mail '%s' — Versand übersprungen.", subject)
        return False

    # Spamfilter bewerten fehlende oder kaputte Kopfzeilen negativ: Date und Message-ID
    # sind Pflicht bzw. üblich, und im From darf nur der Anzeigename kodiert werden
    # ("Don's Café" enthält é), nie die Adresse selbst.
    name, address = parseaddr(cfg["SMTP_FROM"])
    name = name or (cfg.get("BUSINESS_INFO") or {}).get("name", "")
    msg = MIMEMultipart()
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr((name, address), "utf-8")
    msg["To"] = ", ".join(recipients)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=address.rpartition("@")[2] or None)
    msg.attach(MIMEText(body, "plain", "utf-8"))

    for filename, content, subtype in attachments or []:
        part = MIMEApplication(content, _subtype=subtype)
        part.add_header("Content-Disposition", "attachment", filename=filename)
        msg.attach(part)

    server_cls = smtplib.SMTP_SSL if cfg["SMTP_PORT"] == 465 else smtplib.SMTP
    try:
        with server_cls(cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=20) as server:
            if server_cls is smtplib.SMTP and cfg.get("SMTP_USE_TLS", True):
                server.starttls()
            server.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"])
            envelope = recipients + [b for b in bcc or [] if b and b not in recipients]
            server.sendmail(address, envelope, msg.as_string())
        return True
    except (smtplib.SMTPException, OSError) as exc:
        log.error("E-Mail-Versand fehlgeschlagen ('%s' an %s): %s", subject, recipients, exc)
        return False


def _euro(value) -> str:
    return fmt.euro(value)


def _when(order) -> str:
    """„Lieferung am 03.02.2027 um 09:30 Uhr“"""
    return (f"{order.method} am {fmt.date_de(order.pickup_date)}"
            + (f" um {order.pickup_time} Uhr" if order.pickup_time else ""))


def invoice_copy_recipients() -> list[str]:
    cfg = current_app.config
    address = (cfg.get("INVOICE_COPY_EMAIL") or cfg.get("STORE_NOTIFICATION_EMAIL") or "").strip()
    return [address] if address else []


def _invoice_attachments(order, pdf_bytes, xml_bytes, name="Rechnung") -> list:
    attachments = []
    if pdf_bytes:
        attachments.append((f"{name}-{order.id:05d}.pdf", pdf_bytes, "pdf"))
    if pdf_bytes and xml_bytes:
        attachments.append((f"{name}-{order.id:05d}-XRechnung.xml", xml_bytes, "xml"))
    return attachments


def _payment_sentence(order, data, has_invoice: bool) -> str:
    """Zahlungshinweis aus denselben Daten wie die Zahlungsbox der PDF (data.bank_transfer)."""
    if data is not None and data.bank_transfer:
        if has_invoice:
            return (f"Bitte überweise {_euro(data.gross_total)} bis zum {fmt.date_de(data.due_date)} auf das in "
                    f"der Rechnung genannte Konto (Verwendungszweck {data.number}).")
        return "Bitte überweise den Betrag nach Erhalt der Rechnung; Konto und Frist stehen dort."
    return "Bezahlt wird bei der Lieferung." if order.method == "Lieferung" else "Bezahlt wird bei der Abholung."


def _signature(business_name: str) -> str:
    """Absenderangaben unter Kundenmails: Name, Anschrift, Telefon, Website."""
    info = current_app.config.get("BUSINESS_INFO") or {}
    lines = [business_name, info.get("address", "").removesuffix(", Germany")]
    if info.get("phone"):
        lines.append(f"Telefon: {info['phone']}")
    if info.get("website"):
        lines.append(info["website"])
    return "\n".join(line for line in lines if line)


def send_store_notification_fallback(order, business_name: str) -> None:
    """Fallback, falls Matrix nicht konfiguriert ist oder fehlschlägt — die Bestellung
    darf niemals unbemerkt bleiben."""
    lines = [
        f"Neue Bestellung #{order.id} bei {business_name} (Matrix nicht erreichbar/konfiguriert)",
        "",
        f"Name: {order.customer_name}",
        f"E-Mail: {order.email}",
        f"Telefon: {order.phone or '-'}",
        _when(order),
    ]
    if order.method == "Lieferung" and order.address:
        lines.append(f"Adresse: {order.address}")
    lines.append("")
    lines.append("Positionen:")
    for item in order.items():
        price = "auf Anfrage" if item.get("unit_price") is None else _euro(item["unit_price"])
        lines.append(f"- {item['qty']}x {item['name']} ({price})")
    if order.delivery_fee:
        lines.append(f"- Lieferpauschale ({_euro(order.delivery_fee)})")
    lines.append("")
    lines.append(f"Gesamt inkl. USt.: {_euro(order.total_estimate)}")
    if order.message:
        lines.append(f"Hinweis: {order.message}")
    lines.append("")
    lines.append("Bitte manuell im Admin-Prozess bestätigen/ablehnen (Matrix-Bot prüfen).")

    store_email = current_app.config.get("STORE_NOTIFICATION_EMAIL", "")
    _send(f"Neue Bestellung #{order.id} — {business_name}", [store_email], "\n".join(lines))


def _invoice_sentence(pdf_bytes, xml_bytes) -> str:
    if pdf_bytes and xml_bytes:
        return "Die Rechnung findest du im Anhang als PDF und als E-Rechnung (XRechnung, XML)."
    if pdf_bytes:
        return "Die Rechnung findest du im Anhang als PDF."
    return "Die Rechnung schicken wir dir in einer separaten E-Mail."


def send_customer_confirmation(order, business_name: str, pdf_bytes: bytes | None = None,
                               xml_bytes: bytes | None = None, data=None, bcc: list[str] | None = None) -> bool:
    """Annahme der Bestellung, mit Rechnung im Anhang (ohne PDF: Rechnung folgt).
    data: die Rechnungsdaten der angehängten Rechnung (Zahlungsart, Frist, Betrag)."""
    total = data.gross_total if data is not None else order.total_estimate
    body = (
        f"Hallo {order.customer_name},\n\n"
        f"vielen Dank! Deine Bestellung #{order.id} bei {business_name} wurde bestätigt.\n\n"
        f"{_when(order)}.\n"
        f"Gesamtsumme: {_euro(total)}\n\n"
        f"{_invoice_sentence(pdf_bytes, xml_bytes)}\n"
        f"{_payment_sentence(order, data, bool(pdf_bytes))}\n\n"
        f"Bis bald,\n{_signature(business_name)}"
    )
    return _send(
        f"Bestellbestätigung #{order.id} — {business_name}",
        [order.email],
        body,
        attachments=_invoice_attachments(order, pdf_bytes, xml_bytes),
        bcc=bcc if pdf_bytes else None,
    )


def send_customer_invoice(order, business_name: str, pdf_bytes: bytes, xml_bytes: bytes | None = None,
                          data=None, bcc: list[str] | None = None) -> bool:
    """Rechnung nachträglich (z. B. nachdem die Steuernummer eingetragen wurde)."""
    number = data.number if data is not None else f"RE-{order.id:05d}"
    body = (
        f"Hallo {order.customer_name},\n\n"
        f"anbei die Rechnung {number} zu deiner Bestellung #{order.id} ({_when(order)}).\n\n"
        f"{_invoice_sentence(pdf_bytes, xml_bytes)}\n"
        f"{_payment_sentence(order, data, bool(pdf_bytes))}\n\n"
        f"Viele Grüße\n{_signature(business_name)}"
    )
    return _send(f"Rechnung {number} zu deiner Bestellung #{order.id} — {business_name}", [order.email], body,
                 attachments=_invoice_attachments(order, pdf_bytes, xml_bytes), bcc=bcc)


def send_customer_cancellation(order, business_name: str, pdf_bytes: bytes | None = None,
                               xml_bytes: bytes | None = None, original_number: str = "",
                               bcc: list[str] | None = None) -> bool:
    """Stornierung einer bestätigten Bestellung, mit Stornorechnung, falls schon eine
    Rechnung verschickt war."""
    lines = [f"Hallo {order.customer_name},", "",
             f"deine Bestellung #{order.id} ({_when(order)}) wurde storniert."]
    if pdf_bytes:
        lines += ["", f"Die Rechnung {original_number} ist damit aufgehoben. Die Stornorechnung findest du im Anhang"
                  + (" als PDF und als E-Rechnung (XRechnung, XML)." if xml_bytes else " als PDF."),
                  "Falls du schon bezahlt hast, erstatten wir dir den Betrag."]
    lines += ["", f"Viele Grüße\n{_signature(business_name)}"]
    return _send(f"Stornierung deiner Bestellung #{order.id} — {business_name}", [order.email], "\n".join(lines),
                 attachments=_invoice_attachments(order, pdf_bytes, xml_bytes, "Stornorechnung"),
                 bcc=bcc if pdf_bytes else None)


def send_customer_receipt(order, business_name: str) -> bool:
    """Eingangsbestätigung direkt nach dem Absenden (§ 312i BGB), noch keine Annahme."""
    lines = [
        f"Hallo {order.customer_name},", "",
        f"deine Bestellung #{order.id} ist bei uns eingegangen. Don prüft sie und meldet sich per E-Mail"
        f" (Annahme oder Absage zwischen {current_app.config.get('ORDER_DECISION_START', '08:00')}"
        f" und {current_app.config.get('ORDER_DECISION_END', '18:00')} Uhr).",
        "Diese Nachricht ist noch keine Annahme der Bestellung.", "",
        _when(order),
    ]
    if order.address:
        lines.append(f"Lieferadresse: {order.address}")
    lines.append("")
    for item in order.items():
        lines.append(f"- {item['qty']}x {item['name']}: {_euro(item['unit_price'] * item['qty'])}")
    if order.delivery_fee:
        lines.append(f"- Lieferpauschale: {_euro(order.delivery_fee)}")
    lines += [f"Gesamt inkl. USt.: {_euro(order.total_estimate)}", "",
              "Es gelten unsere AGB: https://donscafebistro.de/agb", "", _signature(business_name)]
    return _send(f"Wir haben deine Bestellung #{order.id} erhalten — {business_name}", [order.email],
                 "\n".join(lines))


def send_customer_rejection(order, business_name: str) -> bool:
    body = (
        f"Hallo {order.customer_name},\n\n"
        f"leider können wir deine Bestellung #{order.id} bei {business_name} nicht wie angefragt "
        "annehmen (z. B. wegen Verfügbarkeit oder Terminüberschneidung).\n\n"
        f"Ruf uns gerne an, dann finden wir eine Alternative: {business_name}.\n\n"
        f"Es tut uns leid für die Umstände.\n\n{_signature(business_name)}"
    )
    return _send(f"Zu deiner Bestellung #{order.id} — {business_name}", [order.email], body)
