import hmac
import io
from functools import wraps

from flask import Blueprint, current_app, jsonify, render_template, request, send_file
from werkzeug.exceptions import RequestEntityTooLarge

from ..services.xrechnung import InvoiceValidationError, ValidatorUnavailable, build_invoice, validate_official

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
