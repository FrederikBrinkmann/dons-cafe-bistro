import logging

from flask import Blueprint, current_app, jsonify, request

from ..services.orders import ValidationError, create_order

log = logging.getLogger(__name__)

api_bp = Blueprint("api", __name__, url_prefix="/api")


@api_bp.post("/orders")
def create_order_route():
    data = request.get_json(silent=True) or {}
    try:
        order = create_order(data)
    except ValidationError as exc:
        return jsonify({"error": exc.message}), 400
    except Exception:
        current_app.logger.exception("Unerwarteter Fehler beim Anlegen einer Bestellung.")
        return jsonify({"error": "Es ist ein Fehler aufgetreten. Bitte ruf uns direkt an."}), 500

    return jsonify({"order_id": order.id, "status": order.status}), 201
