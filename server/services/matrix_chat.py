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
from nio import AsyncClient, RoomSendError

log = logging.getLogger(__name__)


def _cfg() -> dict:
    return current_app.config


def is_configured() -> bool:
    cfg = _cfg()
    return bool(
        cfg.get("MATRIX_HOMESERVER")
        and cfg.get("MATRIX_ACCESS_TOKEN")
        and cfg.get("MATRIX_USER_ID")
        and cfg.get("MATRIX_ROOM_ID")
    )


def chef_user_id() -> str:
    return _cfg().get("MATRIX_CHEF_USER_ID", "")


async def build_client() -> AsyncClient:
    """Baut einen eingeloggten Client via Access-Token (kein Passwort-Login nötig)."""
    cfg = _cfg()
    client = AsyncClient(cfg["MATRIX_HOMESERVER"], cfg["MATRIX_USER_ID"])
    client.restore_login(
        user_id=cfg["MATRIX_USER_ID"],
        device_id=cfg.get("MATRIX_DEVICE_ID", "dons-cafe-server"),
        access_token=cfg["MATRIX_ACCESS_TOKEN"],
    )
    return client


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


def _format_order_message(order, business_name: str) -> str:
    items = order.items()
    lines = [f"🆕 Neue Bestellung #{order.id} — {business_name}", ""]
    lines.append(f"👤 {order.customer_name}")
    if order.phone:
        lines.append(f"📞 {order.phone}")
    lines.append(f"✉️ {order.email}")
    when = order.pickup_date + (f" · {order.pickup_time} Uhr" if order.pickup_time else "")
    lines.append(f"🚚 {order.method} — {when}")
    if order.method == "Lieferung" and order.address:
        lines.append(f"📍 {order.address}")
    lines.append("")
    for item in items:
        if item.get("unit_price") is None:
            price = "Preis auf Anfrage"
        else:
            price = f"{item['unit_price']:.2f} € × {item['qty']} = {item['unit_price'] * item['qty']:.2f} €"
        lines.append(f"• {item['qty']}× {item['name']} — {price}")
    if order.delivery_fee:
        lines.append(f"• Lieferpauschale: {order.delivery_fee:.2f} €")
    lines.append("")
    lines.append(f"Gesamt (geschätzt): {order.total_estimate:.2f} €")
    if order.message:
        lines.append(f"\n📝 {order.message}")
    lines.append("")
    lines.append("👉 Zum Bestätigen mit ✅ reagieren, zum Ablehnen mit ❌.")
    return "\n".join(lines)


async def _send_order_to_chef_async(order, business_name: str) -> bool:
    if not is_configured():
        return False
    room_id = _cfg()["MATRIX_ROOM_ID"]
    client = await build_client()
    try:
        text = _format_order_message(order, business_name)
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


def send_order_to_chef(order, business_name: str) -> bool:
    """Sync-Wrapper — für den Aufruf aus dem synchronen Flask-Request-Handler
    (services/orders.py:create_order, läuft im normalen WSGI-Request-Kontext)."""
    if not is_configured():
        return False
    return asyncio.run(_send_order_to_chef_async(order, business_name))


async def send_status_update(order, text: str) -> None:
    """Async — für den Aufruf DIREKT aus dem asyncio-basierten matrix_worker.py
    (services/orders.py:confirm_order/reject_order laufen dort bereits in einem
    Event-Loop, deshalb hier kein asyncio.run() verwenden)."""
    if not is_configured() or not order.matrix_room_id:
        return
    client = await build_client()
    try:
        await _room_send_text(client, order.matrix_room_id, text)
    except Exception:
        log.exception("Matrix-Statusupdate für Bestellung #%s fehlgeschlagen.", order.id)
    finally:
        await client.close()
