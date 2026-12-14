from flask import Blueprint, current_app, jsonify, send_from_directory

site_bp = Blueprint("site", __name__)


@site_bp.get("/")
@site_bp.get("/index.html")
def index():
    return send_from_directory(current_app.config["SITE_DIR"], "index.html")


@site_bp.get("/agb")
@site_bp.get("/agb.html")
def agb():
    return send_from_directory(current_app.config["SITE_DIR"], "agb.html")


@site_bp.get("/impressum")
@site_bp.get("/impressum.html")
def impressum():
    return send_from_directory(current_app.config["SITE_DIR"], "impressum.html")


@site_bp.get("/assets/<path:filename>")
def assets(filename):
    return send_from_directory(current_app.config["SITE_DIR"] / "assets", filename)


@site_bp.get("/health")
def health():
    return jsonify({"status": "ok"})
