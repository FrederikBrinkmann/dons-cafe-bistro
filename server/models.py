from datetime import datetime

from .extensions import db


class Order(db.Model):
    __tablename__ = "orders"

    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    customer_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(255), nullable=False)
    phone = db.Column(db.String(50), nullable=True)

    method = db.Column(db.String(20), nullable=False)  # "Abholung" | "Lieferung"
    pickup_date = db.Column(db.String(10), nullable=False)  # "YYYY-MM-DD"
    pickup_time = db.Column(db.String(5), nullable=True)  # "HH:MM"
    address = db.Column(db.String(255), nullable=True)
    message = db.Column(db.Text, nullable=True)

    items_json = db.Column(db.Text, nullable=False)
    delivery_fee = db.Column(db.Float, nullable=False, default=0.0)
    total_estimate = db.Column(db.Float, nullable=False, default=0.0)

    agb_accepted = db.Column(db.Boolean, nullable=False, default=False)
    lang = db.Column(db.String(2), nullable=False, default="de")

    status = db.Column(db.String(20), nullable=False, default="neu")  # neu | bestaetigt | abgelehnt | storniert
    # Entscheidung, die Don außerhalb der Annahmezeit getroffen hat ("bestaetigen" | "ablehnen");
    # wird zu Beginn der nächsten Annahmezeit ausgeführt.
    pending_action = db.Column(db.String(20), nullable=True)

    matrix_room_id = db.Column(db.String(128), nullable=True)
    matrix_event_id = db.Column(db.String(255), nullable=True)  # Event-ID der Bot-Nachricht (für Reaktionen)

    confirmed_at = db.Column(db.DateTime, nullable=True)
    cancelled_at = db.Column(db.DateTime, nullable=True)

    # Optional, nur für Geschäftskunden: Rechnungsanschrift für die E-Rechnung (XRechnung).
    company = db.Column(db.String(200), nullable=True)
    billing_street = db.Column(db.String(200), nullable=True)
    billing_postcode = db.Column(db.String(10), nullable=True)
    billing_city = db.Column(db.String(100), nullable=True)
    buyer_reference = db.Column(db.String(100), nullable=True)  # Bestellnummer oder Leitweg-ID

    def items(self) -> list[dict]:
        import json

        return json.loads(self.items_json)
