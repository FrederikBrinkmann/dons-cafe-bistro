import asyncio
import json
from datetime import datetime

from server.app import create_app
from server.config import Config
from server.extensions import db
from server.models import Order
from server.services import email, invoice, orders


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"


def test_confirmation_pdf_and_email_never_claim_invoice(monkeypatch):
    app = create_app(TestConfig)
    sent = []
    content = []
    monkeypatch.setattr(email, "_send", lambda *args, **kwargs: sent.append((args, kwargs)))
    monkeypatch.setattr(invoice.SimpleDocTemplate, "build", lambda self, story: content.extend(story))
    with app.app_context():
        order = Order(id=42, created_at=datetime(2030, 1, 1), confirmed_at=datetime(2030, 1, 2),
                      customer_name="Synthetic buyer", email="buyer@example.org", method="Abholung",
                      pickup_date="2030-01-03", items_json=json.dumps([
                          {"name": "On request", "qty": 1, "unit_price": None}]),
                      total_estimate=0, delivery_fee=0, agb_accepted=True)
        pdf = invoice.generate_confirmation_pdf(order)
        email.send_customer_confirmation(order, "Synthetic business", pdf)
    text = " ".join(p.getPlainText() for p in content if hasattr(p, "getPlainText"))
    assert "Bestellbestätigung" in text
    assert "Dies ist keine Rechnung" in text
    assert "bitte ergänzen" not in text
    args, kwargs = sent[0]
    assert "keine Rechnung" in args[2]
    assert "geschätzt" in args[2]
    assert kwargs["attachment"][0] == "Bestellbestaetigung-00042.pdf"


def test_matrix_confirmation_sends_confirmation_only(monkeypatch):
    app = create_app(TestConfig)
    sent, updates = [], []
    monkeypatch.setattr(invoice, "generate_confirmation_pdf", lambda order: b"confirmation")
    monkeypatch.setattr(email, "send_customer_confirmation", lambda *args: sent.append(args))
    async def status(*args, **kwargs):
        updates.append(args[1])
    monkeypatch.setattr(orders.matrix_chat, "send_status_update", status)
    with app.app_context():
        order = Order(customer_name="Synthetic", email="buyer@example.org", method="Abholung",
                      pickup_date="2030-01-03", items_json="[]", total_estimate=0,
                      delivery_fee=0, agb_accepted=True, status="neu")
        db.session.add(order)
        db.session.commit()
        assert asyncio.run(orders.confirm_order(order))
        assert order.status == "bestaetigt"
        assert not asyncio.run(orders.confirm_order(order))
        assert len(sent) == 1 and sent[0][2] == b"confirmation"
        assert "XRechnung (Betrieb)" in updates[0]
