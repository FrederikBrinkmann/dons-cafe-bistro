import hmac
import io
from functools import wraps
from xml.etree import ElementTree as ET

from flask import Blueprint, current_app, jsonify, render_template, request, send_file
from werkzeug.exceptions import RequestEntityTooLarge

from ..services.xrechnung import CAC, CBC, InvoiceValidationError, ValidatorUnavailable, build_invoice, validate_official
from ..extensions import db
from ..models import Order

xrechnung_bp = Blueprint("xrechnung", __name__, url_prefix="/xrechnung")


def operator_only(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_app.config.get("XRECHNUNG_USER", "")
        password = current_app.config.get("XRECHNUNG_PASSWORD", "")
        if not user or len(password) < 24:
            return "XRechnung ist nicht eingerichtet.", 503
        auth = request.authorization
        if not auth or auth.type.lower() != "basic" or not (
            hmac.compare_digest((auth.username or "").encode("utf-8"), user.encode("utf-8"))
            and hmac.compare_digest((auth.password or "").encode("utf-8"), password.encode("utf-8"))
        ):
            return "Anmeldung erforderlich.", 401, {"WWW-Authenticate": 'Basic realm="Dons XRechnung", charset="UTF-8"'}
        response = current_app.make_response(view(*args, **kwargs))
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response
    return wrapped


@xrechnung_bp.get("/")
@operator_only
def form():
    return render_template("xrechnung.html")


@xrechnung_bp.post("/draft")
@operator_only
def draft():
    if not request.is_json or request.content_length is None or request.content_length > 1024:
        return jsonify({"error": "Bitte eine gültige Bestellnummer eingeben."}), 400
    data = request.get_json(silent=True)
    order_id = data.get("order_id") if isinstance(data, dict) else None
    if not isinstance(order_id, str) or not order_id.isascii() or not order_id.isdigit() or len(order_id) > 9 or int(order_id) < 1:
        return jsonify({"error": "Bitte eine gültige Bestellnummer eingeben."}), 400
    order = db.session.get(Order, int(order_id))
    if order is None or order.status != "bestaetigt":
        return jsonify({"error": "Keine bestätigte Bestellung unter dieser Nummer gefunden."}), 404
    items = order.items()
    if not isinstance(items, list) or not 1 <= len(items) <= 30 or not all(isinstance(item, dict) for item in items):
        return jsonify({"error": "Die Bestellpositionen können nicht übernommen werden. Bitte manuell eingeben."}), 400
    return jsonify({
        "buyer_name": order.customer_name,
        "lines": [{"name": str(item.get("name") or ""), "quantity": str(item.get("qty") or "")}
                  for item in items],
    })


@xrechnung_bp.post("/export")
@operator_only
def export():
    if not request.is_json:
        return jsonify({"errors": {"form": "Bitte das Rechnungsformular verwenden."}}), 415
    if request.content_length is None or request.content_length > 65536:
        raise RequestEntityTooLarge()
    try:
        xml = build_invoice(request.get_json(silent=True))
        validate_official(xml)
    except InvoiceValidationError as exc:
        return jsonify({"errors": exc.errors}), 400
    except ValidatorUnavailable as exc:
        current_app.logger.warning("XRechnung-Validierung fehlgeschlagen oder Validator nicht verfügbar.")
        return jsonify({"errors": {"form": str(exc)}}), 503
    return send_file(io.BytesIO(xml), mimetype="application/xml", as_attachment=True,
                     download_name="xrechnung.xml", max_age=0)


@xrechnung_bp.post("/preview")
@operator_only
def preview():
    if not request.is_json or request.content_length is None or request.content_length > 65536:
        return jsonify({"errors": {"form": "Bitte das Rechnungsformular verwenden."}}), 400
    try:
        root = ET.fromstring(build_invoice(request.get_json(silent=True), require_review=False))
    except InvoiceValidationError as exc:
        return jsonify({"errors": exc.errors}), 400
    ns = {"cac": CAC, "cbc": CBC}
    return jsonify({
        "net": root.findtext("cac:LegalMonetaryTotal/cbc:TaxExclusiveAmount", namespaces=ns),
        "tax": root.findtext("cac:TaxTotal/cbc:TaxAmount", namespaces=ns),
        "gross": root.findtext("cac:LegalMonetaryTotal/cbc:PayableAmount", namespaces=ns),
        "taxes": [{"rate": item.findtext("cac:TaxCategory/cbc:Percent", namespaces=ns),
                   "net": item.findtext("cbc:TaxableAmount", namespaces=ns),
                   "tax": item.findtext("cbc:TaxAmount", namespaces=ns)}
                  for item in root.findall("cac:TaxTotal/cac:TaxSubtotal", ns)],
    })
