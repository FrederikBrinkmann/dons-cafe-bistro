"""Eigenständiger Dauerprozess: pollt Telegram auf Bestätigen/Ablehnen-Klicks
des Chefs und verarbeitet sie. Start: `python -m server.telegram_worker`
(oder als eigener Docker-Service, siehe docker-compose.yml).

Läuft unabhängig vom Webserver, teilt sich aber dieselbe App/DB (App-Factory-Pattern).
"""
import logging
import time
from pathlib import Path

from .app import create_app
from .models import Order
from .services import telegram as telegram_service
from .services.orders import confirm_order, reject_order

log = logging.getLogger(__name__)

OFFSET_FILE = Path(__file__).resolve().parent / "instance" / "telegram_offset.txt"


def _load_offset() -> int | None:
    try:
        return int(OFFSET_FILE.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def _save_offset(offset: int) -> None:
    OFFSET_FILE.parent.mkdir(parents=True, exist_ok=True)
    OFFSET_FILE.write_text(str(offset))


def _handle_callback_query(cq: dict) -> None:
    data = cq.get("data", "")
    callback_id = cq.get("id")
    if ":" not in data:
        telegram_service.answer_callback_query(callback_id, "Unbekannte Aktion.")
        return

    action, _, order_id_raw = data.partition(":")
    try:
        order_id = int(order_id_raw)
    except ValueError:
        telegram_service.answer_callback_query(callback_id, "Ungültige Bestellnummer.")
        return

    order = Order.query.get(order_id)
    if not order:
        telegram_service.answer_callback_query(callback_id, "Bestellung nicht gefunden.")
        return

    if order.status != "neu":
        telegram_service.answer_callback_query(callback_id, "Bereits bearbeitet.")
        return

    if action == "confirm":
        confirm_order(order)
        telegram_service.answer_callback_query(callback_id, f"Bestellung #{order.id} bestätigt.")
    elif action == "reject":
        reject_order(order)
        telegram_service.answer_callback_query(callback_id, f"Bestellung #{order.id} abgelehnt.")
    else:
        telegram_service.answer_callback_query(callback_id, "Unbekannte Aktion.")


def run_forever() -> None:
    logging.basicConfig(level=logging.INFO)
    app = create_app()

    with app.app_context():
        if not telegram_service.is_configured():
            log.warning(
                "TELEGRAM_BOT_TOKEN / TELEGRAM_CHEF_CHAT_ID nicht gesetzt — "
                "telegram_worker beendet sich, es gibt nichts zu pollen."
            )
            return

        offset = _load_offset()
        log.info("Telegram-Worker gestartet (offset=%s).", offset)

        while True:
            try:
                updates = telegram_service.get_updates(offset=offset, timeout=25)
            except Exception:
                log.exception("Fehler beim Abrufen von Telegram-Updates, warte 5s.")
                time.sleep(5)
                continue

            for update in updates:
                offset = update["update_id"] + 1
                cq = update.get("callback_query")
                if cq:
                    try:
                        _handle_callback_query(cq)
                    except Exception:
                        log.exception("Fehler bei der Verarbeitung eines Callback-Query.")
                _save_offset(offset)


if __name__ == "__main__":
    run_forever()
