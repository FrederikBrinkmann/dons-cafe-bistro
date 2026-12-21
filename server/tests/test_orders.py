"""Bestellregeln: Preise nur vom Server, Fristen, Adresse, Limit, Kundenmails."""
import asyncio
from datetime import datetime

import pytest

from server.app import create_app
from server.extensions import db
from server.models import Order
from server.routes import api
from server.services import orders
from server.tests.test_einvoice import TestConfig, order_payload


@pytest.fixture
def app(monkeypatch):
    api._recent.clear()
    return create_app(TestConfig)


def post(app, **extra):
    return app.test_client().post("/api/orders", json=order_payload(**extra))


def test_price_list_covers_whole_form(app):
    with app.app_context():
        prices = orders.price_list()
    html = (TestConfig.SITE_DIR / "index.html").read_text(encoding="utf-8")
    assert len(prices) == html.count(' data-price="') > 20
    assert prices["Sucuk"] == 8.0


def test_manipulated_prices_are_rejected(app):
    cheap = [{"name": "Sucuk", "qty": 100, "unit_price": 0.01}]
    assert post(app, items=cheap, total_estimate=1.0).status_code == 400
    assert post(app, items=cheap, total_estimate="NaN").status_code == 400
    assert post(app, items=[{"name": "Sucuk", "qty": 1, "unit_price": 99}], total_estimate=99).status_code == 400
    assert post(app, items=[{"name": "Gratis", "qty": 1, "unit_price": None}], total_estimate=0).status_code == 400


def test_server_sets_price_and_delivery_fee(app):
    response = post(app, method="Lieferung", address="Testweg 1, 24103 Kiel", delivery_fee=0, total_estimate=144.5)
    assert response.status_code == 201, response.get_json()
    with app.app_context():
        order = db.session.get(Order, response.get_json()["order_id"])
        assert (order.delivery_fee, order.total_estimate) == (50.0, 144.5)
    assert post(app, method="Lieferung", address="", total_estimate=144.5).status_code == 400


def test_lead_time(app, monkeypatch):
    # Montag 14:05: 48 Stunden später ist Mittwoch 14:05, Uhrzeiten 08:00 bis 18:00
    monkeypatch.setattr(orders, "local_now", lambda: datetime(2026, 12, 21, 14, 5))
    # angebrochener erster Tag: ohne Uhrzeit nicht, mit einer freien Uhrzeit schon
    response = post(app, pickup_date="2026-12-23", pickup_time="")
    assert response.status_code == 400 and "frühestens um 14:30 Uhr" in response.get_json()["error"]
    assert post(app, pickup_date="2026-12-23", pickup_time="14:00").status_code == 400
    assert post(app, pickup_date="2026-12-23", pickup_time="14:15").status_code == 400  # nicht im 30-Minuten-Raster
    assert post(app, pickup_date="2026-12-23", pickup_time="14:30").status_code == 201
    assert post(app, pickup_date="2026-12-22").status_code == 400
    assert post(app, pickup_date="2026-12-24", pickup_time="").status_code == 201
    # Montag 20:00: Mittwoch ist nach 18:00 nicht mehr buchbar, Donnerstag ganz
    monkeypatch.setattr(orders, "local_now", lambda: datetime(2026, 12, 21, 20, 0))
    assert post(app, pickup_date="2026-12-23", pickup_time="18:00").status_code == 400
    assert post(app, pickup_date="2026-12-24", pickup_time="").status_code == 201


@pytest.mark.parametrize("body", [[], "x", {"agb_accepted": True, "items": 5},
                                  order_payload(items=[1]), order_payload(email="a@b.de, c@d.de"),
                                  order_payload(total_estimate=10**400)])
def test_bad_input_is_400(app, body):
    assert app.test_client().post("/api/orders", json=body).status_code == 400


def test_rate_limit(app):
    app.config["ORDER_RATE_LIMIT"] = 2
    client = app.test_client()
    codes = [client.post("/api/orders", json=order_payload(), headers={"X-Real-IP": "192.0.2.1"}).status_code
             for _ in range(3)]
    assert codes == [201, 201, 429]
    other = client.post("/api/orders", json=order_payload(), headers={"X-Real-IP": "192.0.2.2"})
    assert other.status_code == 201


def test_receipt_and_mail_failure_warning(app, monkeypatch):
    mails, notes = [], []
    monkeypatch.setattr(orders.email_service, "_send", lambda s, r, b, **kw: mails.append((s, r, b)))

    async def note(order, text, client=None):
        notes.append(text)

    monkeypatch.setattr(orders.matrix_chat, "send_status_update", note)
    order_id = post(app).get_json()["order_id"]
    receipt = [m for m in mails if m[1] == ["einkauf@example.org"]][0]
    assert "erhalten" in receipt[0] and "keine Annahme" in receipt[2] and "94,50 €" in receipt[2]
    assert "meldet sich per E-Mail mit Annahme oder Absage" in receipt[2] and "zwischen" not in receipt[2]
    with app.app_context():
        assert asyncio.run(orders.confirm_order(db.session.get(Order, order_id)))
    assert "NICHT gesendet" in notes[0]  # _send lieferte nicht True
