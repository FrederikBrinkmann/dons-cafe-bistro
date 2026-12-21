import logging
import threading
import time

from flask import Blueprint, current_app, jsonify, request

from ..services.orders import (ValidationError, create_order, local_now, slot_rules,
                               validate_and_normalize)

log = logging.getLogger(__name__)

api_bp = Blueprint("api", __name__, url_prefix="/api")


RATE_WINDOW = 600  # Sekunden
_recent: dict[str, list[float]] = {}
_recent_lock = threading.Lock()


def _too_many_orders() -> bool:
    """Einfacher Schutz vor Massenbestellungen. Die IP-Adresse bleibt nur kurz im
    Arbeitsspeicher; X-Real-IP setzt der vorgeschaltete nginx."""
    limit = current_app.config.get("ORDER_RATE_LIMIT", 5)
    if limit <= 0:
        return False
    now = time.monotonic()
    client = request.headers.get("X-Real-IP") or request.remote_addr or "?"
    with _recent_lock:
        for key in list(_recent):
            _recent[key] = [t for t in _recent[key] if now - t < RATE_WINDOW]
            if not _recent[key]:
                del _recent[key]
        hits = _recent.setdefault(client, [])
        if len(hits) >= limit:
            return True
        hits.append(now)
        return False


@api_bp.get("/order-slots")
def order_slots():
    """Terminregeln für das Bestellformular; der Browser rechnet damit die Auswahl aus."""
    config = current_app.config
    response = jsonify(slot_rules().public(local_now(), config.get("ORDER_DECISION_START", "08:00"),
                                           config.get("ORDER_DECISION_END", "18:00")))
    response.headers["Cache-Control"] = "no-store"
    return response


@api_bp.post("/orders")
def create_order_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    try:
        validate_and_normalize(data)  # Tippfehler zählen nicht für das Limit
        if _too_many_orders():
            return jsonify({"error": "Zu viele Bestellungen in kurzer Zeit. Bitte ruf uns an: 0178 9303643."}), 429
        order = create_order(data)
    except ValidationError as exc:
        return jsonify({"error": exc.message}), 400
    except Exception:
        current_app.logger.exception("Unerwarteter Fehler beim Anlegen einer Bestellung.")
        return jsonify({"error": "Es ist ein Fehler aufgetreten. Bitte ruf uns direkt an."}), 500

    return jsonify({"order_id": order.id, "status": order.status}), 201
