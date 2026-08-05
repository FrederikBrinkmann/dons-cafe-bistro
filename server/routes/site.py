from flask import Blueprint, current_app, jsonify, send_from_directory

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


@site_bp.get("/health")
def health():
    return jsonify({"status": "ok"})
