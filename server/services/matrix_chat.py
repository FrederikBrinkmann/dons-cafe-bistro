"""Anbindung an Matrix (z. B. matrix.org) statt Telegram.

Matrix kennt keine Inline-Buttons wie Telegram. Stattdessen bestätigt/lehnt der Chef
eine Bestellung ab, indem er auf die Bot-Nachricht mit ✅ bzw. ❌ REAGIERT (Emoji-
Reaktion, in jedem Matrix-Client wie Element nativ vorhanden). Der matrix_worker.py
hört auf genau diese Reaktionen.

WICHTIG: Der Raum zwischen Bot und Chef darf NICHT verschlüsselt sein — sonst würde
zusätzlich eine E2E-Crypto-Stack-Abhängigkeit (libolm) nötig, die hier bewusst
vermieden wird. Siehe README.md für die Einrichtung.
"""
import asyncio
import logging

from flask import current_app
from nio import AsyncClient, LoginError, RoomSendError

from . import fmt

log = logging.getLogger(__name__)


def _cfg() -> dict:
    return current_app.config


def is_configured() -> bool:
    cfg = _cfg()
    return bool(
        cfg.get("MATRIX_HOMESERVER")
        and cfg.get("MATRIX_PASSWORD")
        and cfg.get("MATRIX_USER_ID")
        and cfg.get("MATRIX_ROOM_ID")
    )


def chef_user_id() -> str:
    return _cfg().get("MATRIX_CHEF_USER_ID", "")


def room_id() -> str:
    return _cfg().get("MATRIX_ROOM_ID", "")


async def send_room_text(client: AsyncClient, text: str) -> None:
    """Kurze Antwort in den Bestellraum (z. B. auf einen Textbefehl)."""
    try:
        await _room_send_text(client, room_id(), text)
    except Exception:
        log.exception("Matrix-Nachricht fehlgeschlagen.")


async def build_client(device_id: str | None = None) -> AsyncClient:
    """Baut einen eingeloggten Client per Benutzername+Passwort (m.login.password).

    matrix.org gibt seit der Umstellung auf den Matrix Authentication Service (MAS)
    kurzlebige Access-Tokens aus (Präfix "mat_") — ein einmal aus Element kopierter
    Token wird nach wenigen Stunden ungültig ("M_UNKNOWN_TOKEN"). Deshalb loggt sich
    der Client bei jedem Aufruf frisch per Passwort ein, statt einen fest in .env
    hinterlegten Token zu nutzen.

    WICHTIG: `device_id` MUSS sich von der Device-ID des lang laufenden
    matrix_worker.py-Sync-Clients unterscheiden, wenn hier — z. B. beim Versenden
    einer einzelnen Nachricht aus dem Web-Prozess — parallel zum Worker eingeloggt
    wird. Ein zweiter Login mit DERSELBEN Device-ID invalidiert bei matrix.org/MAS
    das Access-Token der ersten Session, wodurch der Worker seinen sync_forever()
    danach dauerhaft mit Auth-Fehlern hängen lässt (deshalb `_ephemeral_device_id()`
    für alle Einmal-Sends unten)."""
    cfg = _cfg()
    client = AsyncClient(cfg["MATRIX_HOMESERVER"], cfg["MATRIX_USER_ID"])
    response = await client.login_raw(
        {
            "type": "m.login.password",
            "identifier": {"type": "m.id.user", "user": cfg["MATRIX_USER_ID"]},
            "password": cfg["MATRIX_PASSWORD"],
            "device_id": device_id or cfg.get("MATRIX_DEVICE_ID", "dons-cafe-server"),
            "initial_device_display_name": "Dons Café Bestell-Bot",
        }
    )
    if isinstance(response, LoginError):
        await client.close()
        raise RuntimeError(f"Matrix-Login fehlgeschlagen: {response}")
    return client


def _ephemeral_device_id() -> str:
    """Eigene, stabile Device-ID für kurzlebige Sende-und-Schließen-Logins (neue
    Bestellung an den Chef, Status-Update ohne übergebenen Client) — bewusst
    verschieden von MATRIX_DEVICE_ID, damit diese Logins nicht die Session des
    lang laufenden matrix_worker.py-Sync-Clients invalidieren (siehe build_client())."""
    base = _cfg().get("MATRIX_DEVICE_ID", "dons-cafe-server")
    return f"{base}-notify"


async def _room_send_text(client: AsyncClient, room_id: str, text: str) -> str | None:
    response = await client.room_send(
        room_id=room_id,
        message_type="m.room.message",
        content={"msgtype": "m.text", "body": text},
    )
    if isinstance(response, RoomSendError):
        log.error("Matrix room_send fehlgeschlagen: %s", response)
        return None
    return response.event_id


def _format_order_message(order, business_name: str, note: str = "") -> str:
    items = order.items()
    lines = [f"🆕 Neue Bestellung #{order.id} — {business_name}", ""]
    lines.append(f"👤 {order.customer_name}")
    if order.phone:
        lines.append(f"📞 {order.phone}")
    lines.append(f"✉️ {order.email}")
    when = fmt.date_de(order.pickup_date) + (f" · {order.pickup_time} Uhr" if order.pickup_time else "")
    lines.append(f"🚚 {order.method} — {when}")
    if order.method == "Lieferung" and order.address:
        lines.append(f"📍 {order.address}")
    lines.append("")
    for item in items:
        if item.get("unit_price") is None:
            price = "Preis auf Anfrage"
        else:
            price = f"{fmt.euro(item['unit_price'])} × {item['qty']} = {fmt.euro(item['unit_price'] * item['qty'])}"
        lines.append(f"• {item['qty']}× {item['name']} — {price}")
    if order.delivery_fee:
        lines.append(f"• Lieferpauschale: {fmt.euro(order.delivery_fee)}")
    lines.append("")
    lines.append(f"Gesamt inkl. USt.: {fmt.euro(order.total_estimate)}")
    if order.message:
        lines.append(f"\n📝 {order.message}")
    lines.append("")
    lines.append("👉 Zum Bestätigen mit ✅ reagieren, zum Ablehnen mit ❌.")
    lines.append(f"Später: „storno {order.id}“ storniert die bestätigte Bestellung, "
                 f"„rechnung {order.id}“ schickt die Rechnung erneut.")
    if note:
        lines.append(note)
    return "\n".join(lines)


async def _send_order_to_chef_async(order, business_name: str, note: str = "") -> bool:
    if not is_configured():
        return False
    room_id = _cfg()["MATRIX_ROOM_ID"]
    client = await build_client(device_id=_ephemeral_device_id())
    try:
        text = _format_order_message(order, business_name, note)
        event_id = await _room_send_text(client, room_id, text)
        if not event_id:
            return False
        order.matrix_room_id = room_id
        order.matrix_event_id = event_id
        return True
    except Exception:
        log.exception("Matrix-Versand für Bestellung #%s fehlgeschlagen.", order.id)
        return False
    finally:
        await client.close()


def send_order_to_chef(order, business_name: str, note: str = "") -> bool:
    """Sync-Wrapper — für den Aufruf aus dem synchronen Flask-Request-Handler
    (services/orders.py:create_order, läuft im normalen WSGI-Request-Kontext)."""
    if not is_configured():
        return False
    return asyncio.run(_send_order_to_chef_async(order, business_name, note))


async def send_status_update(order, text: str, client: AsyncClient | None = None) -> None:
    """Async — für den Aufruf DIREKT aus dem asyncio-basierten matrix_worker.py
    (services/orders.py:confirm_order/reject_order laufen dort bereits in einem
    Event-Loop, deshalb hier kein asyncio.run() verwenden).

    WICHTIG: Wenn der Aufrufer bereits einen eingeloggten Client hat (der
    Dauer-Sync-Client aus matrix_worker.py), MUSS der übergeben werden statt
    hier per build_client() neu einzuloggen. Ein zweiter Login mit derselben
    MATRIX_DEVICE_ID invalidiert sonst das Access-Token des Dauer-Clients
    (matrix.org/MAS erlaubt nur ein aktives Token pro Device), wodurch dessen
    sync_forever()-Loop danach dauerhaft mit Auth-Fehlern hängen bleibt."""
    if not is_configured() or not order.matrix_room_id:
        return
    owns_client = client is None
    if owns_client:
        client = await build_client(device_id=_ephemeral_device_id())
    try:
        await _room_send_text(client, order.matrix_room_id, text)
    except Exception:
        log.exception("Matrix-Statusupdate für Bestellung #%s fehlgeschlagen.", order.id)
    finally:
        if owns_client:
            await client.close()
