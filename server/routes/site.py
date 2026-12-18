from pathlib import Path
import hmac
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, jsonify, request, send_from_directory
from sqlalchemy import and_, case, func, or_, text

from ..extensions import db
from ..models import Order

site_bp = Blueprint("site", __name__)


@site_bp.get("/")
def index():
    return send_from_directory(current_app.config["SITE_DIR"], "index.html")


@site_bp.get("/agb")
def agb():
    return send_from_directory(current_app.config["SITE_DIR"], "agb.html")


@site_bp.get("/impressum")
def impressum():
    return send_from_directory(current_app.config["SITE_DIR"], "impressum.html")


@site_bp.get("/assets/<path:filename>")
def assets(filename):
    return send_from_directory(current_app.config["SITE_DIR"] / "assets", filename)


@site_bp.get("/internal/order-metrics")
def order_metrics():
    """Private, read-only aggregate gauges; never emit order-supplied labels."""
    token_file = current_app.config.get("ORDER_METRICS_TOKEN_FILE", "")
    if not token_file:
        return "Order metrics not configured\n", 503, {"Cache-Control": "no-store"}
    try:
        with open(token_file, "rb") as secret_file:
            secret = secret_file.read(4097).strip()
    except OSError:
        current_app.logger.error("Order metrics token is unavailable")
        return "Order metrics not configured\n", 503, {"Cache-Control": "no-store"}
    if len(secret) < 32 or len(secret) > 4096:
        current_app.logger.error("Order metrics token has invalid length")
        return "Order metrics not configured\n", 503, {"Cache-Control": "no-store"}
    authorization = request.headers.get("Authorization", "")
    if not authorization.startswith("Bearer ") or not hmac.compare_digest(
        authorization[7:].encode("utf-8"), secret
    ):
        return "Unauthorized\n", 401, {"Cache-Control": "no-store"}

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    fixed_statuses = ("neu", "bestaetigt", "abgelehnt")
    statuses = [(s, Order.status == s) for s in fixed_statuses]
    statuses.append(("other", or_(Order.status.not_in(fixed_statuses), Order.status.is_(None))))
    periods = [(name, and_(Order.created_at >= now - timedelta(days=days), Order.created_at <= now))
               for name, days in (("1d", 1), ("7d", 7), ("30d", 30))]
    amount = Order.total_estimate
    buckets = [
        ("0_50", and_(amount >= 0, amount < 50)),
        ("50_100", and_(amount >= 50, amount < 100)),
        ("100_250", and_(amount >= 100, amount < 250)),
        ("250_plus", and_(amount >= 250, amount < 1_000_000_000)),
        ("invalid", or_(amount.is_(None), amount < 0, amount >= 1_000_000_000)),
    ]
    def count_if(condition):
        return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)
    queries = [count_if(condition) for _, condition in statuses + periods + buckets]
    try:
        counts = db.session.execute(db.select(*queries)).one()
    except Exception:
        current_app.logger.exception("Order metrics query failed")
        return "Order metrics unavailable\n", 503, {"Cache-Control": "no-store"}

    result = [
        "# HELP dons_orders_by_status Current orders by status; rejected is not notification failure.",
        "# TYPE dons_orders_by_status gauge",
    ]
    offset = 0
    for metric, label, values in (
        ("dons_orders_by_status", "status", statuses),
        ("dons_orders_created", "period", periods),
        ("dons_orders_estimate_bucket", "range_eur", buckets),
    ):
        if offset:
            result.extend([
                f"# HELP {metric} " + (
                    "Orders created in the trailing UTC period." if label == "period"
                    else "Current order count by estimated value; not revenue."
                ),
                f"# TYPE {metric} gauge",
            ])
        for name, _ in values:
            result.append(f'{metric}{{{label}="{name}"}} {counts[offset]}')
            offset += 1
    return "\n".join(result) + "\n", 200, {
        "Content-Type": "text/plain; version=0.0.4; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }


@site_bp.get("/health")
def health():
    """Liveness: der Prozess antwortet."""
    return jsonify({"status": "ok"})


@site_bp.get("/ready")
def ready():
    """Readiness: Datenbank erreichbar und Website-Dateien vorhanden."""
    try:
        db.session.execute(text("SELECT 1"))
        site_ok = (Path(current_app.config["SITE_DIR"]) / "index.html").is_file()
    except Exception:
        current_app.logger.exception("Readiness-Check fehlgeschlagen")
        return jsonify({"status": "unavailable"}), 503
    if not site_ok:
        return jsonify({"status": "unavailable"}), 503
    return jsonify({"status": "ready"})
