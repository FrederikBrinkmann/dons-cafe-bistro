import logging
from pathlib import Path

import yaml
from flask import Flask
from sqlalchemy import inspect, text

from .config import Config
from .extensions import db
from .models import Order
from .routes.api import api_bp
from .routes.site import site_bp
from .services.einvoice import seller_settings
from .services.slots import SlotRules, to_minutes


def _load_business_info(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    except FileNotFoundError:
        logging.getLogger(__name__).warning("business.yaml nicht gefunden unter %s", path)
        return {}


def _add_missing_columns() -> None:
    """Ergänzt neue, optionale Spalten in einer bestehenden Datenbank.

    db.create_all() legt nur fehlende Tabellen an, keine Spalten; ohne diesen Schritt
    würde eine produktive orders.db nach dem Update nicht mehr funktionieren. Nur
    nullable Spalten, daher ist ADD COLUMN gefahrlos und idempotent."""
    table = Order.__table__
    existing = {column["name"] for column in inspect(db.engine).get_columns(table.name)}
    for column in table.columns:
        if column.name in existing:
            continue
        if not column.nullable:
            raise RuntimeError(f"Pflichtspalte {column.name} fehlt in {table.name}; Migration nötig.")
        ddl = column.type.compile(dialect=db.engine.dialect)
        with db.engine.begin() as connection:
            connection.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{column.name}" {ddl}'))
        logging.getLogger(__name__).info("Spalte %s.%s ergänzt.", table.name, column.name)


def create_app(config_class: type = Config) -> Flask:
    logging.basicConfig(level=logging.INFO)

    app = Flask(__name__)
    app.config.from_object(config_class)

    # Instance-Ordner immer sicherstellen (Default-DB liegt dort; bei überschriebener
    # DATABASE_URL ist das mkdir harmlos).
    (Path(__file__).resolve().parent / "instance").mkdir(parents=True, exist_ok=True)

    db.init_app(app)

    app.config["BUSINESS_INFO"] = _load_business_info(app.config["BUSINESS_DATA_FILE"])

    # Fehler in den Terminregeln (.env) sofort beim Start melden, nicht erst bei der ersten Bestellung.
    SlotRules.from_config(app.config)
    decision = [to_minutes(app.config.get(key, "")) for key in ("ORDER_DECISION_START", "ORDER_DECISION_END")]
    if None in decision or decision[0] >= decision[1]:
        raise ValueError("ORDER_DECISION_START/ORDER_DECISION_END: bitte als HH:MM angeben, Beginn vor Ende.")

    # Ohne Steuernummer/USt-IdNr. werden keine Rechnungen verschickt (orders.issue_invoice):
    # beim Start laut melden, nicht erst bei der ersten bestätigten Bestellung.
    if not app.config.get("TESTING"):
        seller = seller_settings(app.config, app.config["BUSINESS_INFO"])
        if not seller.has_tax_id():
            logging.getLogger(__name__).error(
                "SELLER_TAX_NUMBER bzw. SELLER_VAT_ID fehlt oder ist ungültig: Bestätigungen gehen ohne "
                "Rechnung raus, bis die Steuernummer in .env steht.")

    app.register_blueprint(site_bp)
    app.register_blueprint(api_bp)

    with app.app_context():
        db.create_all()
        _add_missing_columns()

    return app


if __name__ == "__main__":
    application = create_app()
    application.run(host="0.0.0.0", port=8000, debug=False)
