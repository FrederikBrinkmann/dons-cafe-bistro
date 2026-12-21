"""Eigenständiger Dauerprozess: verbindet sich per Matrix-Sync mit dem Homeserver
und wartet auf ✅/❌-Reaktionen des Chefs auf Bestellnachrichten.

Außerhalb der Annahmezeit (ORDER_DECISION_START/END) wird eine Reaktion nur vorgemerkt
und zu Beginn der nächsten Annahmezeit ausgeführt (orders.run_due_decisions, jede Minute).
Textbefehle des Chefs im Raum: „storno 57“ storniert eine bestätigte Bestellung
(mit Stornorechnung), „rechnung 57“ schickt die abgelegte Rechnung (erneut).

Start: `python -m server.matrix_worker` (oder als eigener Docker-Service, siehe
docker-compose.yml). Läuft unabhängig vom Webserver, teilt sich aber dieselbe
App/DB (App-Factory-Pattern).
"""
import asyncio
import logging
import re
import time
from pathlib import Path

from nio import AsyncClient, InviteMemberEvent, ReactionEvent, RoomMessageText

from .app import create_app
from .extensions import db
from .models import Order
from .services import matrix_chat
from .services.orders import CONFIRM, REJECT, cancel_order, decide, run_due_decisions, send_invoice

log = logging.getLogger(__name__)

NEXT_BATCH_FILE = Path(__file__).resolve().parent / "instance" / "matrix_next_batch.txt"

CONFIRM_EMOJI = {"✅", "👍", "+1"}
REJECT_EMOJI = {"❌", "👎", "-1"}
COMMAND = re.compile(r"\s*(storno|rechnung)\s*#?\s*([0-9]+)\s*", re.IGNORECASE)
DUE_CHECK_SECONDS = 60


def _load_next_batch() -> str | None:
    try:
        token = NEXT_BATCH_FILE.read_text().strip()
        return token or None
    except FileNotFoundError:
        return None


def _save_next_batch(token: str) -> None:
    NEXT_BATCH_FILE.parent.mkdir(parents=True, exist_ok=True)
    NEXT_BATCH_FILE.write_text(token)


async def run_forever() -> None:
    logging.basicConfig(level=logging.INFO)
    app = create_app()

    with app.app_context():
        if not matrix_chat.is_configured():
            log.warning(
                "Matrix nicht konfiguriert (MATRIX_HOMESERVER/MATRIX_PASSWORD/"
                "MATRIX_USER_ID/MATRIX_ROOM_ID) — matrix_worker beendet sich, es "
                "gibt nichts zu tun."
            )
            return

        client: AsyncClient = await matrix_chat.build_client()
        chef_user_id = matrix_chat.chef_user_id()
        order_room = matrix_chat.room_id()

        async def on_reaction(room, event: ReactionEvent) -> None:
            if event.sender == client.user_id:
                return  # eigene Reaktionen ignorieren
            if chef_user_id and event.sender != chef_user_id:
                log.info("Reaktion von %s ignoriert (nicht der konfigurierte Chef).", event.sender)
                return

            with app.app_context():
                order = Order.query.filter_by(matrix_event_id=event.reacts_to).first()
                if not order or order.status != "neu":
                    return
                # Clients (z. B. Element) hängen oft den Variation-Selector U+FE0F an
                # Emoji an ("✅️" statt "✅") — beim Vergleich entfernen, sonst matcht nichts.
                key = event.key.replace("️", "")
                action = CONFIRM if key in CONFIRM_EMOJI else REJECT if key in REJECT_EMOJI else None
                if action:
                    result = await decide(order, action, matrix_client=client)
                    log.info("Bestellung #%s per Matrix-Reaktion (%s): %s %s.", order.id, event.key, action, result)

        started_ms = int(time.time() * 1000)

        async def on_message(room, event: RoomMessageText) -> None:
            if event.sender == client.user_id or room.room_id != order_room:
                return
            if chef_user_id and event.sender != chef_user_id:
                return
            # Beim ersten Sync liefert der Server ältere Nachrichten mit: Befehle nur ab Start.
            if event.server_timestamp < started_ms - 60_000:
                return
            match = COMMAND.fullmatch(event.body or "")
            if not match:
                return
            command, order_id = match[1].lower(), int(match[2])
            with app.app_context():
                order = db.session.get(Order, order_id)
                if order is None:
                    await matrix_chat.send_room_text(client, f"ℹ️ Bestellung #{order_id} gibt es nicht.")
                    return
                if command == "storno":
                    await cancel_order(order, matrix_client=client)
                else:
                    await send_invoice(order, matrix_client=client)
                log.info("Befehl „%s %s“ von %s ausgeführt.", command, order_id, event.sender)

        async def on_invite(room, event: InviteMemberEvent) -> None:
            if room.room_id in client.rooms:
                return
            await client.join(room.room_id)
            log.info("Raum-Einladung angenommen: %s", room.room_id)

        client.add_event_callback(on_reaction, ReactionEvent)
        client.add_event_callback(on_message, RoomMessageText)
        client.add_event_callback(on_invite, InviteMemberEvent)

        next_batch = _load_next_batch()
        if next_batch:
            client.next_batch = next_batch

        async def periodic_offset_save() -> None:
            while True:
                await asyncio.sleep(5)
                if client.next_batch:
                    _save_next_batch(client.next_batch)

        async def periodic_due_decisions() -> None:
            while True:
                try:
                    with app.app_context():
                        done = await run_due_decisions(matrix_client=client)
                        if done:
                            log.info("%s vorgemerkte Entscheidung(en) ausgeführt.", done)
                except Exception:
                    log.exception("Vorgemerkte Entscheidungen fehlgeschlagen.")
                await asyncio.sleep(DUE_CHECK_SECONDS)

        log.info("Matrix-Worker gestartet, warte auf ✅/❌-Reaktionen im Raum %s …", client.user_id)
        saver_task = asyncio.create_task(periodic_offset_save())
        due_task = asyncio.create_task(periodic_due_decisions())
        try:
            # full_state nur beim allerersten Sync (kein gespeicherter next_batch) anfordern —
            # sync_forever() reicht full_state sonst bei JEDER Sync-Iteration an den Server
            # durch, was matrix.org nach kurzer Zeit mit Rate-Limiting/Fehlern quittiert und
            # den Worker in einer Endlosschleife ohne funktionierenden Sync hängen lässt.
            await client.sync_forever(timeout=30000, full_state=not next_batch)
        finally:
            saver_task.cancel()
            due_task.cancel()
            await client.close()


def main() -> None:
    asyncio.run(run_forever())


if __name__ == "__main__":
    main()
