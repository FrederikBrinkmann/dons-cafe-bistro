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

log = logging.getLogger(__name__)


def _send(subject: str, recipients: list[str], body: str,
          attachments: list[tuple[str, bytes, str]] | None = None) -> bool:
    """True, wenn der Mailserver die Nachricht angenommen hat."""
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
            server.sendmail(address, recipients, msg.as_string())
        return True
    except (smtplib.SMTPException, OSError) as exc:
        log.error("E-Mail-Versand fehlgeschlagen ('%s' an %s): %s", subject, recipients, exc)
        return False


def _euro(value: float) -> str:
    return f"{value:.2f} €".replace(".", ",")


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
        f"{order.method}: {order.pickup_date} {order.pickup_time or ''}".strip(),
    ]
    if order.method == "Lieferung" and order.address:
        lines.append(f"Adresse: {order.address}")
    lines.append("")
    lines.append("Positionen:")
    for item in order.items():
        price = "auf Anfrage" if item.get("unit_price") is None else f"{item['unit_price']:.2f} €"
        lines.append(f"- {item['qty']}x {item['name']} ({price})")
    lines.append("")
    lines.append(f"Gesamt (geschätzt): {order.total_estimate:.2f} €")
    if order.message:
        lines.append(f"Hinweis: {order.message}")
    lines.append("")
    lines.append("Bitte manuell im Admin-Prozess bestätigen/ablehnen (Matrix-Bot prüfen).")

    store_email = current_app.config.get("STORE_NOTIFICATION_EMAIL", "")
    _send(f"Neue Bestellung #{order.id} — {business_name}", [store_email], "\n".join(lines))


def send_customer_confirmation(order, business_name: str, pdf_bytes: bytes,
                               xml_bytes: bytes | None = None) -> bool:
    attachments = [(f"Rechnung-{order.id:05d}.pdf", pdf_bytes, "pdf")]
    if xml_bytes:
        attachments.append((f"Rechnung-{order.id:05d}-XRechnung.xml", xml_bytes, "xml"))
    body = (
        f"Hallo {order.customer_name},\n\n"
        f"vielen Dank! Deine Bestellung #{order.id} bei {business_name} wurde bestätigt.\n\n"
        f"{order.method} am {order.pickup_date}"
        + (f" um {order.pickup_time} Uhr" if order.pickup_time else "")
        + ".\n"
        f"Gesamtsumme: {order.total_estimate:.2f} €\n\n"
        + ("Die Rechnung findest du im Anhang als PDF und als E-Rechnung (XRechnung, XML).\n"
           if xml_bytes else "Die Rechnung findest du im Anhang als PDF.\n")
        + ("Bitte überweise den Betrag innerhalb der in der Rechnung genannten Frist.\n\n"
           if xml_bytes else "Zahlung erfolgt bei Abholung bzw. Lieferung.\n\n")
        + f"Bis bald,\n{_signature(business_name)}"
    )
    return _send(
        f"Bestellbestätigung #{order.id} — {business_name}",
        [order.email],
        body,
        attachments=attachments,
    )


def send_customer_receipt(order, business_name: str) -> bool:
    """Eingangsbestätigung direkt nach dem Absenden (§ 312i BGB), noch keine Annahme."""
    lines = [
        f"Hallo {order.customer_name},", "",
        f"deine Bestellung #{order.id} ist bei uns eingegangen. Don prüft sie und meldet sich per E-Mail"
        f" (Annahme oder Absage zwischen {current_app.config.get('ORDER_DECISION_START', '08:00')}"
        f" und {current_app.config.get('ORDER_DECISION_END', '18:00')} Uhr).",
        "Diese Nachricht ist noch keine Annahme der Bestellung.", "",
        f"{order.method} am {'.'.join(reversed(order.pickup_date.split('-')))}"
        + (f" um {order.pickup_time} Uhr" if order.pickup_time else ""),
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
