import logging
from pathlib import Path

import yaml
from flask import Flask

from .config import Config
from .extensions import db
from .routes.api import api_bp
from .routes.site import site_bp
from .routes.xrechnung import xrechnung_bp


def _load_business_info(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    except FileNotFoundError:
        logging.getLogger(__name__).warning("business.yaml nicht gefunden unter %s", path)
        return {}


def create_app(config_class: type = Config) -> Flask:
    logging.basicConfig(level=logging.INFO)

    app = Flask(__name__)
    app.config.from_object(config_class)

    # Instance-Ordner immer sicherstellen (Default-DB liegt dort; bei überschriebener
    # DATABASE_URL ist das mkdir harmlos).
    (Path(__file__).resolve().parent / "instance").mkdir(parents=True, exist_ok=True)

    db.init_app(app)

    app.config["BUSINESS_INFO"] = _load_business_info(app.config["BUSINESS_DATA_FILE"])

    app.register_blueprint(site_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(xrechnung_bp)

    with app.app_context():
        db.create_all()

    return app


if __name__ == "__main__":
    application = create_app()
    application.run(host="0.0.0.0", port=8000, debug=False)
