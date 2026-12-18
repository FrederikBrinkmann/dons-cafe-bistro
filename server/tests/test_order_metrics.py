import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from server.app import create_app
from server.config import Config
from server.extensions import db
from server.models import Order

TOKEN = "synthetic-only-token-0123456789abcdef"


@pytest.fixture
def metrics_client(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN)

    class TestConfig(Config):
        TESTING = True
        SQLALCHEMY_DATABASE_URI = "sqlite://"
        ORDER_METRICS_TOKEN_FILE = str(token_file)

    app = create_app(TestConfig)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with app.app_context():
        for status, amount, age in [("neu", 0, 0), ("bestaetigt", 50, 2),
                                    ("abgelehnt", 100, 8), ('secret-label"', 250, 40),
                                    ("neu", -1, 0), ("neu", 1_000_000_000, -2)]:
            db.session.add(Order(
                created_at=now - timedelta(days=age), customer_name="private-person",
                email="private@example.org", message="private-text", status=status,
                method="Abholung", pickup_date="2030-01-01",
                items_json=json.dumps([{"name": "private-item"}]),
                total_estimate=amount, delivery_fee=0, agb_accepted=True,
            ))
        db.session.commit()
    return app.test_client()


def test_metrics_authentication_and_disabled_mode(metrics_client):
    assert metrics_client.get("/internal/order-metrics").status_code == 401
    assert metrics_client.get("/internal/order-metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    metrics_client.application.config["ORDER_METRICS_TOKEN_FILE"] = ""
    assert metrics_client.get("/internal/order-metrics").status_code == 503


def test_missing_or_short_token_file_fails_closed(metrics_client, tmp_path):
    path = tmp_path / "short-token"
    path.write_text("too-short")
    metrics_client.application.config["ORDER_METRICS_TOKEN_FILE"] = str(path)
    assert metrics_client.get("/internal/order-metrics", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 503
    path.unlink()
    assert metrics_client.get("/internal/order-metrics", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 503


def test_empty_table_reports_zero_not_missing_series(metrics_client):
    with metrics_client.application.app_context():
        db.session.query(Order).delete()
        db.session.commit()
    response = metrics_client.get("/internal/order-metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    assert 'dons_orders_by_status{status="neu"} 0' in response.get_data(as_text=True)
    assert 'dons_orders_created{period="30d"} 0' in response.get_data(as_text=True)


def test_metrics_only_exposes_bounded_aggregate_labels(metrics_client):
    response = metrics_client.get("/internal/order-metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.mimetype == "text/plain"
    result = response.get_data(as_text=True)
    assert 'dons_orders_by_status{status="neu"} 3' in result
    assert 'dons_orders_by_status{status="other"} 1' in result
    assert 'dons_orders_created{period="1d"} 2' in result
    assert 'dons_orders_created{period="7d"} 3' in result
    assert 'dons_orders_created{period="30d"} 4' in result
    assert 'dons_orders_estimate_bucket{range_eur="invalid"} 2' in result
    for private in ("private-person", "private@example.org", "private-text", "private-item", "secret-label"):
        assert private not in result


def test_query_failure_is_not_reported_as_empty(metrics_client, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("synthetic database failure")
    monkeypatch.setattr(db.session, "execute", fail)
    response = metrics_client.get("/internal/order-metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 503
    assert b"dons_orders" not in response.data


def test_metrics_does_not_write_to_database(metrics_client):
    statements = []
    def collect(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    with metrics_client.application.app_context():
        engine = db.engine
        event.listen(engine, "before_cursor_execute", collect)
        try:
            response = metrics_client.get("/internal/order-metrics", headers={"Authorization": f"Bearer {TOKEN}"})
        finally:
            event.remove(engine, "before_cursor_execute", collect)
    assert response.status_code == 200
    assert statements and all(statement.lstrip().upper().startswith("SELECT") for statement in statements)
