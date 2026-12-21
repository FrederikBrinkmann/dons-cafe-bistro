from pathlib import Path

from flask import Blueprint, current_app, jsonify, send_from_directory
from sqlalchemy import text

from ..extensions import db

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


@site_bp.get("/datenschutz")
def datenschutz():
    return send_from_directory(current_app.config["SITE_DIR"], "datenschutz.html")


@site_bp.get("/robots.txt")
def robots():
    return send_from_directory(current_app.config["SITE_DIR"], "robots.txt")


@site_bp.get("/sitemap.xml")
def sitemap():
    return send_from_directory(current_app.config["SITE_DIR"], "sitemap.xml")


@site_bp.get("/assets/<path:filename>")
def assets(filename):
    return send_from_directory(current_app.config["SITE_DIR"] / "assets", filename)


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
