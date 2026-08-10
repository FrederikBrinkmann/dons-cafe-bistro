"""Eigenständiger Dauerprozess: verbindet sich per Matrix-Sync mit dem Homeserver
und wartet auf ✅/❌-Reaktionen des Chefs auf Bestellnachrichten.

Start: `python -m server.matrix_worker` (oder als eigener Docker-Service, siehe
docker-compose.yml). Läuft unabhängig vom Webserver, teilt sich aber dieselbe
App/DB (App-Factory-Pattern).
"""
import asyncio
import logging
from pathlib import Path

from nio import AsyncClient, InviteMemberEvent, ReactionEvent

from .app import create_app
from .models import Order
from .services import matrix_chat
from .services.orders import confirm_order, reject_order

log = logging.getLogger(__name__)

NEXT_BATCH_FILE = Path(__file__).resolve().parent / "instance" / "matrix_next_batch.txt"

CONFIRM_EMOJI = {"✅", "👍", "+1"}
REJECT_EMOJI = {"❌", "👎", "-1"}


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
                if key in CONFIRM_EMOJI:
                    await confirm_order(order, matrix_client=client)
                    log.info("Bestellung #%s per Matrix-Reaktion (%s) bestätigt.", order.id, event.key)
                elif key in REJECT_EMOJI:
                    await reject_order(order, matrix_client=client)
                    log.info("Bestellung #%s per Matrix-Reaktion (%s) abgelehnt.", order.id, event.key)

        async def on_invite(room, event: InviteMemberEvent) -> None:
            if room.room_id in client.rooms:
                return
            await client.join(room.room_id)
            log.info("Raum-Einladung angenommen: %s", room.room_id)

        client.add_event_callback(on_reaction, ReactionEvent)
        client.add_event_callback(on_invite, InviteMemberEvent)

        next_batch = _load_next_batch()
        if next_batch:
            client.next_batch = next_batch

        async def periodic_offset_save() -> None:
            while True:
                await asyncio.sleep(5)
                if client.next_batch:
                    _save_next_batch(client.next_batch)

        log.info("Matrix-Worker gestartet, warte auf ✅/❌-Reaktionen im Raum %s …", client.user_id)
        saver_task = asyncio.create_task(periodic_offset_save())
        try:
            # full_state nur beim allerersten Sync (kein gespeicherter next_batch) anfordern —
            # sync_forever() reicht full_state sonst bei JEDER Sync-Iteration an den Server
            # durch, was matrix.org nach kurzer Zeit mit Rate-Limiting/Fehlern quittiert und
            # den Worker in einer Endlosschleife ohne funktionierenden Sync hängen lässt.
            await client.sync_forever(timeout=30000, full_state=not next_batch)
        finally:
            saver_task.cancel()
            await client.close()


def main() -> None:
    asyncio.run(run_forever())


if __name__ == "__main__":
    main()
