"""Dünner Wrapper um die Telegram Bot HTTP-API (keine Zusatz-Library nötig)."""
import logging

import requests
from flask import current_app

API_URL = "https://api.telegram.org/bot{token}/{method}"

log = logging.getLogger(__name__)


def _token() -> str:
    return current_app.config.get("TELEGRAM_BOT_TOKEN", "")


def _chat_id() -> str:
    return current_app.config.get("TELEGRAM_CHEF_CHAT_ID", "")


def is_configured() -> bool:
    return bool(_token() and _chat_id())


def _call(method: str, payload: dict | None = None, params: dict | None = None, timeout: int = 15):
    token = _token()
    if not token:
        log.warning("TELEGRAM_BOT_TOKEN nicht gesetzt — Telegram-Aufruf '%s' übersprungen.", method)
        return None
    url = API_URL.format(token=token, method=method)
    try:
        if payload is not None:
            resp = requests.post(url, json=payload, timeout=timeout)
        else:
            resp = requests.get(url, params=params or {}, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            log.error("Telegram-API-Fehler bei %s: %s", method, data)
            return None
        return data
    except requests.RequestException as exc:
        log.error("Telegram-Request fehlgeschlagen (%s): %s", method, exc)
        return None


def send_order_to_chef(order, business_name: str) -> bool:
    """Schickt die neue Bestellung an den Chef mit Bestätigen/Ablehnen-Buttons.

    Setzt bei Erfolg order.telegram_chat_id / order.telegram_message_id (nicht committen,
    das macht der Aufrufer). Gibt True bei Erfolg zurück, sonst False (dann sollte der
    Aufrufer auf den E-Mail-Fallback ausweichen).
    """
    if not is_configured():
        return False

    items = order.items()
    lines = [f"🆕 *Neue Bestellung #{order.id}* — {business_name}", ""]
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
    lines.append(f"*Gesamt (geschätzt): {order.total_estimate:.2f} €*")
    if order.message:
        lines.append(f"\n📝 {order.message}")

    payload = {
        "chat_id": _chat_id(),
        "text": "\n".join(lines),
        "parse_mode": "Markdown",
        "reply_markup": {
            "inline_keyboard": [
                [
                    {"text": "✅ Bestätigen", "callback_data": f"confirm:{order.id}"},
                    {"text": "❌ Ablehnen", "callback_data": f"reject:{order.id}"},
                ]
            ]
        },
    }
    result = _call("sendMessage", payload=payload)
    if result:
        order.telegram_chat_id = str(_chat_id())
        order.telegram_message_id = result["result"]["message_id"]
        return True
    return False


def edit_message(chat_id: str | None, message_id: int | None, text: str) -> None:
    if not is_configured() or not chat_id or not message_id:
        return
    _call(
        "editMessageText",
        payload={
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "Markdown",
        },
    )


def answer_callback_query(callback_query_id: str, text: str = "") -> None:
    _call("answerCallbackQuery", payload={"callback_query_id": callback_query_id, "text": text})


def get_updates(offset: int | None = None, timeout: int = 25) -> list[dict]:
    if not _token():
        return []
    params = {"timeout": timeout, "allowed_updates": '["callback_query"]'}
    if offset is not None:
        params["offset"] = offset
    result = _call("getUpdates", params=params, timeout=timeout + 10)
    if not result:
        return []
    return result.get("result", [])
